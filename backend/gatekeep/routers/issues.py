from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import gitcmd
from ..access import (check_participate, check_read, check_write, create_pull_row, git_dir,
                      load_repo, next_number)
from ..auth import Actor, audit, current_actor, optional_actor
from ..db import get_db, now, retry_on_conflict
from ..pipeline import backlog_column, ensure_board, insert_card

router = APIRouter(prefix="/api/repos/{owner}/{name}", tags=["issues"])


class IssueBody(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    body: str = Field(default="", max_length=20000)
    # Planning the issue is a separate act from filing it, so it is opt-in and
    # gated on board:write rather than riding along on issues:write.
    add_to_board: bool = False


class IssuePatch(BaseModel):
    title: str | None = Field(default=None, max_length=250)
    body: str | None = Field(default=None, max_length=20000)
    state: str | None = None


class CommentBody(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class PullBody(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    body: str = Field(default="", max_length=20000)
    head_branch: str = Field(min_length=1, max_length=200)
    base_branch: str = Field(default="", max_length=200)


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["author"] = {"kind": d.pop("author_kind"), "name": d.pop("author_name"),
                   "id": d.pop("author_id")}
    return d


# --------------------------------------------------------------------------- #
# issues
# --------------------------------------------------------------------------- #

@router.get("/issues")
def list_issues(owner: str, name: str, state: str = Query(default="open"),
                actor: Actor | None = Depends(optional_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    sql = "SELECT * FROM issues WHERE repo_id = ?"
    args: list = [repo["id"]]
    if state in ("open", "closed"):
        sql += " AND state = ?"
        args.append(state)
    sql += " ORDER BY number DESC"
    rows = conn.execute(sql, args).fetchall()
    counts = dict(conn.execute(
        "SELECT state, COUNT(*) FROM issues WHERE repo_id=? GROUP BY state",
        (repo["id"],)).fetchall())
    return {"issues": [_row(r) for r in rows],
            "counts": {"open": counts.get("open", 0), "closed": counts.get("closed", 0)}}


@router.post("/issues", status_code=201)
@retry_on_conflict
def create_issue(owner: str, name: str, body: IssueBody,
                 actor: Actor = Depends(current_actor),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    if check_participate(repo, actor):
        check_write(repo, actor, "issues:write")
        if body.add_to_board:
            check_write(repo, actor, "board:write")
    elif body.add_to_board:
        # Filing a bug is participation; putting work on someone else's board
        # is not.
        raise HTTPException(status_code=403, detail="not your board")
    ts = now()

    number = next_number(conn, "issues", repo["id"])
    cur = conn.execute(
        """INSERT INTO issues (repo_id, number, title, body, state, author_id,
                               author_kind, author_name, created_at, updated_at)
           VALUES (?,?,?,?, 'open', ?,?,?,?,?)""",
        (repo["id"], number, body.title, body.body,
         actor.user_id if actor.kind == "user" else None,
         actor.kind, actor.name, ts, ts),
    )
    audit(conn, actor, "issue.open", repo["id"], f"#{number} {body.title}")

    card_number = None
    if body.add_to_board:
        board = ensure_board(conn, repo["id"])
        col = backlog_column(conn, board["id"])
        if col is None:
            raise HTTPException(status_code=400, detail="board has no columns")
        card = insert_card(conn, repo_id=repo["id"], board_id=board["id"],
                           column_id=col["id"], title=body.title,
                           body=body.body, actor=actor,
                           issue_id=cur.lastrowid)
        card_number = card["number"]

    out = _row(conn.execute("SELECT * FROM issues WHERE id=?",
                            (cur.lastrowid,)).fetchone())
    out["card_number"] = card_number
    return out


@router.get("/issues/{number}")
def get_issue(owner: str, name: str, number: int,
              actor: Actor | None = Depends(optional_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    row = conn.execute("SELECT * FROM issues WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="issue not found")
    comments = conn.execute(
        "SELECT * FROM issue_comments WHERE issue_id=? ORDER BY id",
        (row["id"],)).fetchall()
    return {"issue": _row(row), "comments": [_row(c) for c in comments]}


@router.patch("/issues/{number}")
def patch_issue(owner: str, name: str, number: int, body: IssuePatch,
                actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "issues:write")
    row = conn.execute("SELECT * FROM issues WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="issue not found")
    fields, values = [], []
    if body.title is not None:
        fields.append("title = ?"); values.append(body.title)
    if body.body is not None:
        fields.append("body = ?"); values.append(body.body)
    if body.state is not None:
        if body.state not in ("open", "closed"):
            raise HTTPException(status_code=400, detail="state must be open or closed")
        fields.append("state = ?"); values.append(body.state)
        fields.append("closed_at = ?")
        values.append(now() if body.state == "closed" else None)
    if fields:
        values += [now(), row["id"]]
        conn.execute(f"UPDATE issues SET {', '.join(fields)}, updated_at=? WHERE id=?",
                     values)
        audit(conn, actor, f"issue.{body.state or 'edit'}", repo["id"], f"#{number}")
    return _row(conn.execute("SELECT * FROM issues WHERE id=?", (row["id"],)).fetchone())


@router.post("/issues/{number}/comments", status_code=201)
def comment(owner: str, name: str, number: int, body: CommentBody,
            actor: Actor = Depends(current_actor),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    if check_participate(repo, actor):
        check_write(repo, actor, "issues:write")
    row = conn.execute("SELECT * FROM issues WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="issue not found")
    cur = conn.execute(
        """INSERT INTO issue_comments (issue_id, body, author_id, author_kind,

                                       author_name, created_at)
           VALUES (?,?,?,?,?,?)""",
        (row["id"], body.body, actor.user_id if actor.kind == "user" else None,
         actor.kind, actor.name, now()),
    )
    conn.execute("UPDATE issues SET updated_at=? WHERE id=?", (now(), row["id"]))
    audit(conn, actor, "issue.comment", repo["id"], f"#{number}")
    return _row(conn.execute("SELECT * FROM issue_comments WHERE id=?",
                             (cur.lastrowid,)).fetchone())


# --------------------------------------------------------------------------- #
# pull requests
# --------------------------------------------------------------------------- #

@router.get("/pulls")
def list_pulls(owner: str, name: str, state: str = Query(default="open"),
               actor: Actor | None = Depends(optional_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    sql = "SELECT * FROM pulls WHERE repo_id = ?"
    args: list = [repo["id"]]
    if state in ("open", "closed", "merged"):
        sql += " AND state = ?"
        args.append(state)
    sql += " ORDER BY number DESC"
    rows = conn.execute(sql, args).fetchall()
    counts = dict(conn.execute(
        "SELECT state, COUNT(*) FROM pulls WHERE repo_id=? GROUP BY state",
        (repo["id"],)).fetchall())
    return {"pulls": [_row(r) for r in rows],
            "counts": {"open": counts.get("open", 0),
                       "closed": counts.get("closed", 0),
                       "merged": counts.get("merged", 0)}}


@router.post("/pulls", status_code=201)
@retry_on_conflict
def create_pull(owner: str, name: str, body: PullBody,
                actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "pulls:write")
    gd = git_dir(repo)
    base = body.base_branch or repo["default_branch"]
    for ref in (body.head_branch, base):
        try:
            gitcmd.resolve(gd, ref)
        except gitcmd.GitError as e:
            raise HTTPException(status_code=400, detail=f"unknown branch: {ref}") from e
    if body.head_branch == base:
        raise HTTPException(status_code=400,
                            detail="head and base are the same branch")
    return _row(create_pull_row(conn, repo, actor, body.title, body.body,
                                body.head_branch, base))


@router.get("/pulls/{number}")
def get_pull(owner: str, name: str, number: int,
             actor: Actor | None = Depends(optional_actor),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    row = conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pull request not found")
    gd = git_dir(repo)
    diff = None
    try:
        diff = gitcmd.diff_refs(gd, row["base_branch"], row["head_branch"])
    except gitcmd.GitError:
        diff = None
    return {"pull": _row(row), "diff": diff}


@router.post("/pulls/{number}/merge")
def merge_pull(owner: str, name: str, number: int,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    row = conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pull request not found")
    if row["state"] != "open":
        raise HTTPException(status_code=409, detail=f"pull request is {row['state']}")
    gd = git_dir(repo)
    base, head = row["base_branch"], row["head_branch"]
    try:
        base_sha, head_sha = gitcmd.resolve(gd, base), gitcmd.resolve(gd, head)
        mb = gitcmd.merge_base(gd, base_sha, head_sha)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if mb != base_sha:
        raise HTTPException(
            status_code=409,
            detail="base has moved on — only fast-forward merges are supported for now",
        )
    gitcmd.run(gd, "update-ref", f"refs/heads/{base}", head_sha, base_sha)
    ts = now()
    conn.execute(
        "UPDATE pulls SET state='merged', merged_at=?, updated_at=? WHERE id=?",
        (ts, ts, row["id"]))
    conn.execute("UPDATE repos SET updated_at=? WHERE id=?", (ts, repo["id"]))
    audit(conn, actor, "pull.merge", repo["id"], f"#{number} {head} -> {base}")
    return {"merged": True, "sha": head_sha}


@router.patch("/pulls/{number}")
def close_pull(owner: str, name: str, number: int, body: IssuePatch,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    row = conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pull request not found")
    if body.state not in (None, "open", "closed"):
        raise HTTPException(status_code=400, detail="state must be open or closed")
    if row["state"] == "merged":
        raise HTTPException(status_code=409, detail="pull request is already merged")
    if body.state:
        conn.execute("UPDATE pulls SET state=?, updated_at=? WHERE id=?",
                     (body.state, now(), row["id"]))
        audit(conn, actor, f"pull.{body.state}", repo["id"], f"#{number}")
    return _row(conn.execute("SELECT * FROM pulls WHERE id=?", (row["id"],)).fetchone())
