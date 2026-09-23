from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import checks, gitcmd, mergegate, pipeline, risk
from ..access import (check_participate, check_read, check_write, create_pull_row, git_dir,
                      load_repo)
from ..auth import Actor, audit, current_actor, optional_actor
from ..db import get_db, now, retry_on_conflict
from ..pipeline import ensure_card, file_issue, merge_pull_row, settle_pull

router = APIRouter(prefix="/api/repos/{owner}/{name}", tags=["issues"])


class IssueBody(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    body: str = Field(default="", max_length=20000)
    # None means "if you may": an owner's issue lands in Backlog, and so does an
    # agent's when its token carries board:write. Putting work on the board is
    # still a second write behind a second scope (rule 3) — issues:write alone
    # files the issue and stops there, and asking for the card outright is a 403.
    add_to_board: bool | None = None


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


class MergeBody(BaseModel):
    method: str = Field(default="merge", pattern="^(merge|squash|rebase)$")
    # Both optional: empty means the same default GitHub would write.
    commit_title: str = Field(default="", max_length=250)
    commit_message: str = Field(default="", max_length=20000)


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["author"] = {"kind": d.pop("author_kind"), "name": d.pop("author_name"),
                   "id": d.pop("author_id")}
    return d


def _cards_by_issue(conn: sqlite3.Connection, repo_id: int) -> dict[int, dict]:
    """Where each issue's card is in the pipeline — enough for the Issues page
    to show it without a trip to the board. Newest card wins if there are two."""
    rows = conn.execute(
        """SELECT c.id, c.issue_id, c.number, c.stage, c.size, c.plan_gap, c.branch, c.pull_number,
                  c.run_id, c.agent_id, bc.role AS column_role, bc.name AS column_name,
                  r.status AS run_status, r.verify_status, a.name AS agent_name,
                  p.state AS pull_state,
                  (SELECT COUNT(*) FROM agent_runs x WHERE x.card_id = c.id) AS card_runs,
                  (SELECT SUM(x.cost_usd) FROM agent_runs x WHERE x.card_id = c.id)
                      AS card_cost_usd
           FROM cards c
           JOIN boards b          ON b.id = c.board_id
           JOIN board_columns bc  ON bc.id = c.column_id
           LEFT JOIN agent_runs r ON r.id = c.run_id
           LEFT JOIN agents a     ON a.id = c.agent_id
           LEFT JOIN pulls p      ON p.repo_id = b.repo_id AND p.number = c.pull_number
           WHERE b.repo_id=? AND c.issue_id IS NOT NULL ORDER BY c.id""",
        (repo_id,)).fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        d = dict(r)
        out[d.pop("issue_id")] = d
    return out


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
    cards = _cards_by_issue(conn, repo["id"])
    issues = []
    for r in rows:
        d = _row(r)
        d["card"] = cards.get(r["id"])
        issues.append(d)
    return {"issues": issues,
            "counts": {"open": counts.get("open", 0), "closed": counts.get("closed", 0)}}


@router.post("/issues", status_code=201)
@retry_on_conflict
def create_issue(owner: str, name: str, body: IssueBody,
                 actor: Actor = Depends(current_actor),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    if check_participate(repo, actor):
        check_write(repo, actor, "issues:write")
        on_board = body.add_to_board
        if on_board is None:
            on_board = actor.kind == "user" or actor.can("board:write")
        if on_board:
            check_write(repo, actor, "board:write")
    elif body.add_to_board:
        # Filing a bug is participation; putting work on someone else's board
        # is not.
        raise HTTPException(status_code=403, detail="not your board")
    else:
        on_board = False

    try:
        row, card_number = file_issue(conn, repo, actor, body.title, body.body,
                                      on_board=on_board)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    out = _row(row)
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
    issue = _row(row)
    issue["card"] = _cards_by_issue(conn, repo["id"]).get(row["id"])
    return {"issue": issue, "comments": [_row(c) for c in comments]}


@router.post("/issues/{number}/card", status_code=201)
def issue_to_board(owner: str, name: str, number: int,
                   actor: Actor = Depends(current_actor),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Put an issue that was filed without a card — by a visitor, or by an agent
    with only issues:write — onto the board. Idempotent."""
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    row = conn.execute("SELECT * FROM issues WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="issue not found")
    try:
        ensure_card(conn, repo, actor, row["id"], row["title"], row["body"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _cards_by_issue(conn, repo["id"])[row["id"]]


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
    merge = None
    check = risk_row = ready = None
    if row["state"] == "open":
        merge = gitcmd.merge_status(gd, row["base_branch"], row["head_branch"])
        merge["defaults"] = {m: merge_message(gd, row, m)
                             for m in gitcmd.MERGE_METHODS}
        # Read off the tip as it is now, never off the body: the body was
        # true of one commit and this pull may have moved since.
        owner_view = (actor is not None and actor.kind == "user"
                      and actor.user_id == repo["owner_id"])
        check = checks.pull_state(conn, repo, row, owner_view=owner_view)
        # Risk is decided once per (pull, head) and kept; readiness is
        # computed on every read, because every one of its inputs can move.
        risk_row = risk.to_json(risk.decide(conn, repo, row, gd))
        ready = pipeline.readiness(conn, repo, row)
        # The gate's newest answer, refreshed on read: a decision that has
        # not changed writes no row, so a page reload costs nothing kept.
        gate = mergegate.to_json(mergegate.evaluate(conn, repo, row))
    else:
        gate = mergegate.to_json(mergegate.newest(conn, row["id"]))
    return {"pull": _row(row), "diff": diff, "merge": merge, "check": check,
            "risk": risk_row, "readiness": ready, "gate": gate}


def merge_message(gd, pull: sqlite3.Row, method: str) -> dict[str, str]:
    """The commit text GitHub would write for this pull, as a title and a body
    the person can edit before confirming. Rebase writes no commit of its own."""
    number, title = pull["number"], pull["title"]
    if method == "merge":
        return {"title": f"Merge pull request #{number} from {pull['head_branch']}",
                "message": title}
    if method == "squash":
        subjects = []
        try:
            subjects = [c["subject"] for c in gitcmd.diff_refs(
                gd, pull["base_branch"], pull["head_branch"])["commits"]]
        except gitcmd.GitError:
            pass
        body = "\n".join(f"* {s}" for s in reversed(subjects))
        return {"title": f"{title} (#{number})", "message": body}
    return {"title": "", "message": ""}


@router.post("/pulls/{number}/merge")
def merge_pull(owner: str, name: str, number: int, body: MergeBody | None = None,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Land the pull the way GitHub's button does: a merge commit, a squash or
    a rebase, with the base wherever it is now. Only a conflict stops it, and
    the answer then names the files so the person knows what to go and fix."""
    body = body or MergeBody()
    repo = load_repo(conn, owner, name)
    # Its own scope: a merge moves the default branch, and neither pushing a
    # branch nor opening a pull is the same authority (rule 33).
    check_write(repo, actor, "pulls:merge")
    row = conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pull request not found")
    if row["state"] != "open":
        raise HTTPException(status_code=409, detail=f"pull request is {row['state']}")
    gd = git_dir(repo)
    base, head = row["base_branch"], row["head_branch"]
    for ref in (head, base):
        try:
            gitcmd.resolve(gd, ref)
        except gitcmd.GitError as e:
            raise HTTPException(status_code=409,
                                detail=f"branch no longer exists: {ref}") from e

    # Rebase writes no commit of its own, so it takes no text. For the other
    # two, an edited title or message replaces the default pair as one.
    default = merge_message(gd, row, body.method)
    edited = bool(body.commit_title.strip() or body.commit_message.strip())
    title = (body.commit_title if edited else default["title"]).strip()
    message = (body.commit_message if edited else default["message"]).strip()
    title = title or default["title"]
    title = title.splitlines()[0][:250] if title else ""
    text = title + ("\n\n" + message if message else "") + "\n"

    # A person merging over the gate's answer is an override, and the audit
    # row says which decision it overrode. The button itself is unchanged.
    gate = mergegate.newest(conn, row["id"])
    over = f" over gate decision #{gate['id']} ({gate['decision']})" if gate else ""
    try:
        sha = merge_pull_row(conn, repo, actor, row, body.method, text, note=over)
    except gitcmd.MergeConflict as e:
        raise HTTPException(
            status_code=409,
            detail={"message": f"{head} has conflicts with {base} that must be "
                               "resolved before it can merge",
                    "conflicts": e.files}) from e
    except gitcmd.GitError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"merged": True, "sha": sha, "method": body.method}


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
        gate = mergegate.newest(conn, row["id"]) if body.state == "closed" else None
        over = f" over gate decision #{gate['id']} ({gate['decision']})" if gate else ""
        audit(conn, actor, f"pull.{body.state}", repo["id"], f"#{number}{over}")
        if body.state == "closed" and row["state"] == "open":
            settle_pull(conn, repo, actor, row, "closed")
    return _row(conn.execute("SELECT * FROM pulls WHERE id=?", (row["id"],)).fetchone())
