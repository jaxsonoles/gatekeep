from __future__ import annotations

import re
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator

from .. import apps, community, deploy, gitcmd, pipeline
from ..access import check_read, check_write, git_dir, load_repo, repo_json
from ..auth import Actor, audit, current_actor, optional_actor, require_human
from ..db import get_db, now
from ..pin import PinHeader, demand as demand_pin

router = APIRouter(prefix="/api/repos", tags=["repos"])

README_NAMES = ("README.md", "README.markdown", "README.rst", "README.txt",
                "README", "readme.md", "Readme.md")


class CreateRepoBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    is_private: bool = False
    initialize: bool = True
    # The form ticks both: a repository here is taken to be an internal tool
    # with a page, so it starts from the dashboard template, with the start
    # and check commands that go with it, and is put on the tailnet as it is
    # made. The API leaves them off so a bare repository is one field away.
    template: bool = False
    deploy: bool = False
    default_branch: str = Field(default="main", max_length=64)

    @field_validator("name", "default_branch")
    @classmethod
    def _valid(cls, v: str) -> str:
        if not gitcmd.NAME_RE.match(v):
            raise ValueError("must start alphanumeric; letters, digits, . _ - only")
        return v


class UpdateRepoBody(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    is_private: bool | None = None
    default_branch: str | None = Field(default=None, max_length=256)
    # verify_cmd, agent_write and agent_approval are deliberately absent — see
    # set_verify_cmd() and set_agent_policy().

    @field_validator("default_branch")
    @classmethod
    def _valid(cls, v: str | None) -> str | None:
        if v is not None and not gitcmd.REF_RE.match(v):
            raise ValueError("not a branch name")
        return v


class VerifyCmdBody(BaseModel):
    verify_cmd: str = Field(default="", max_length=500)


class AgentPolicyBody(BaseModel):
    agent_write: bool | None = None
    agent_approval: bool | None = None
    auto_approve: bool | None = None
    auto_mode: bool | None = None
    auto_loop: bool | None = None
    auto_merge: bool | None = None


class AgentNotesBody(BaseModel):
    agent_notes: str = Field(default="", max_length=8000)


class SetupCmdBody(BaseModel):
    setup_cmd: str = Field(default="", max_length=500)


class BudgetBody(BaseModel):
    budget_usd_month: float = Field(default=0, ge=0, le=100000)


SCOPES = ("mine", "community", "all")


def _visible(conn: sqlite3.Connection, actor: Actor | None,
             scope: str = "all", topic: str = "") -> list[sqlite3.Row]:
    """Repos the actor may read, narrowed by scope.

    mine       — owned by the actor (the dashboard)
    community  — published by someone else (the catalog)
    all        — everything readable, the pre-multi-account list
    """
    where, args = ["1"], []
    if actor is None:
        where.append("r.is_private = 0")
    elif actor.kind == "agent":
        where.append("r.owner_id = ?"); args.append(actor.user_id)
        if actor.repo_id is not None:
            where.append("r.id = ?"); args.append(actor.repo_id)
    else:
        where.append("(r.is_private = 0 OR r.owner_id = ?)"); args.append(actor.user_id)
    if scope == "mine":
        where.append("r.owner_id = ?"); args.append(actor.user_id if actor else -1)
    elif scope == "community":
        where.append("r.published = 1 AND r.is_private = 0 AND r.owner_id != ?")
        args.append(actor.user_id if actor else -1)
    if topic:
        where.append(community.topic_clause("r")); args.append(f"%,{topic},%")
    sql = f"""SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
              FROM repos r JOIN users u ON u.id = r.owner_id
              WHERE {' AND '.join(where)} ORDER BY r.updated_at DESC"""
    return conn.execute(sql, args).fetchall()


def _summary(conn: sqlite3.Connection, repo: sqlite3.Row,
             actor: Actor | None = None, light: bool = False) -> dict[str, Any]:
    """One repo for a list. `light` skips the two git calls (is_empty, log) —
    the catalog shows every published repo on the instance, and two processes
    per card is the difference between a page and a fan spinning."""
    gd = git_dir(repo)
    stars = conn.execute("SELECT COUNT(*) FROM stars WHERE repo_id=?",
                         (repo["id"],)).fetchone()[0]

    issues = conn.execute(
        "SELECT COUNT(*) FROM issues WHERE repo_id=? AND state='open'",
        (repo["id"],)).fetchone()[0]
    pulls = conn.execute(
        "SELECT COUNT(*) FROM pulls WHERE repo_id=? AND state='open'",
        (repo["id"],)).fetchone()[0]
    cards = conn.execute(
        """SELECT COUNT(*) FROM cards c JOIN boards b ON b.id = c.board_id
           WHERE b.repo_id = ?""", (repo["id"],)).fetchone()[0]
    empty, last = None, None
    owner_view = (actor is not None and actor.kind == "user"
                  and actor.user_id == repo["owner_id"])
    spent = pipeline.month_spend(conn, repo["id"]) if owner_view and not light else None
    if not light:
        empty = not gd.exists() or gitcmd.is_empty(gd)
        if not empty:
            commits = gitcmd.log(gd, repo["default_branch"], limit=1)
            last = commits[0] if commits else None
    extra: dict[str, Any] = {
        "stars": stars, "open_issues": issues, "open_pulls": pulls,
        "card_count": cards, "empty": empty, "last_commit": last,
    }
    if spent is not None:
        extra["spent_usd_month"] = spent
    return repo_json(repo, extra, actor, conn=None if light else conn)



# --------------------------------------------------------------------------- #
# collection
# --------------------------------------------------------------------------- #

@router.get("")
def list_repos(actor: Actor | None = Depends(optional_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               q: str = Query(default=""), scope: str = Query(default="all"),
               topic: str = Query(default="")):
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"scope must be one of {SCOPES}")
    if topic and not community.TOPIC_RE.match(topic):
        return {"repos": [], "topics": []}
    rows = _visible(conn, actor, scope, topic)
    if q:
        rows = [r for r in rows if community.matches(r, q, "name", "description")]
    light = scope == "community"
    out: dict[str, Any] = {
        "repos": [_summary(conn, r, actor, light) for r in rows],
        "topics": community.topic_counts(rows)}
    if scope == "community" and actor is not None and actor.kind == "user":
        # The catalog deliberately withholds your own repos, which reads as a
        # failed publish on an instance where you are the only account. Hand
        # back what you published so the page can show it rather than deny it.
        yours = [r for r in _visible(conn, actor, "mine") if r["published"]]
        out["yours"] = [_summary(conn, r, actor, True) for r in yours]
    return out



def _deploy_note(conn: sqlite3.Connection, body: CreateRepoBody) -> str:
    """Why a repository made with `deploy` on is created without its
    deployment, or "". Decided before the PIN is asked for and before
    anything touches the disk: a refusal is a sentence on the repository
    page, never a failed creation."""
    if not body.initialize:
        return ("the repository is empty until the plan lands — "
                "turn Deploy to tailnet on from the repository page then")
    if not body.template:
        return "the repository has no start command — set one on the Preview tab first"
    return deploy.instance_refusal(conn) or ""


@router.post("", status_code=201)
def create_repo(body: CreateRepoBody, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function"),
                offered: str | None = PinHeader):
    owner = conn.execute("SELECT * FROM users WHERE id=?", (actor.user_id,)).fetchone()
    exists = conn.execute("SELECT 1 FROM repos WHERE owner_id=? AND name=?",
                          (actor.user_id, body.name)).fetchone()
    if exists:
        raise HTTPException(status_code=409, detail="you already have a repo by that name")
    note = _deploy_note(conn, body) if body.deploy else ""
    if body.deploy and not note:
        # The same PIN the switch asks for (rule 27), before the repository
        # exists: a wrong guess makes nothing.
        demand_pin(conn, actor, offered)
    try:
        gd = gitcmd.init_repo(owner["username"], body.name, body.default_branch)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if body.initialize:
        if body.template:
            files = apps.template_files(body.name, body.description)
        else:
            title = f"# {body.name}\n"
            desc = f"\n{body.description}\n" if body.description else "\n"
            files = {"README.md": title + desc}
        gitcmd.commit_files(gd, body.default_branch, files,
                            owner["display_name"] or owner["username"],
                            owner["email"] or "local@gatekeep.local",
                            "Initial commit")

    ts = now()
    cur = conn.execute(
        """INSERT INTO repos (owner_id, name, description, default_branch,
                              is_private, is_app, preview_cmd, verify_cmd,
                              created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (actor.user_id, body.name, body.description, body.default_branch,
         int(body.is_private), int(body.template),
         apps.PREVIEW_CMD if body.template else "",
         apps.VERIFY_CMD if body.template else "", ts, ts),
    )
    audit(conn, actor, "repo.create", cur.lastrowid,
          f"{body.name} (template)" if body.template else body.name)
    repo = load_repo(conn, owner["username"], body.name)
    if body.deploy and not note:
        try:
            deploy.enable(conn, repo, actor)
        except (RuntimeError, deploy.tailnet.TailnetError) as exc:
            note = str(exc)
    data = _summary(conn, repo, actor)
    data["note"] = f"Created, but not deployed: {note}." if note else ""
    return data


# --------------------------------------------------------------------------- #
# single repo
# --------------------------------------------------------------------------- #

@router.get("/{owner}/{name}")
def get_repo(owner: str, name: str, actor: Actor | None = Depends(optional_actor),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    gd = git_dir(repo)
    data = _summary(conn, repo, actor)
    starred = False
    if actor:
        starred = conn.execute("SELECT 1 FROM stars WHERE user_id=? AND repo_id=?",
                               (actor.user_id, repo["id"])).fetchone() is not None
    data.update({
        "starred": starred,
        "branches": gitcmd.branches(gd) if gd.exists() else [],
        "tags": gitcmd.tags(gd) if gd.exists() else [],
        "commit_count": gitcmd.commit_count(gd, repo["default_branch"]) if gd.exists() else 0,
        "size_bytes": gitcmd.repo_size_bytes(gd) if gd.exists() else 0,
    })
    return data


@router.patch("/{owner}/{name}")
def update_repo(owner: str, name: str, body: UpdateRepoBody,
                actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    fields, values = [], []
    for key in ("description", "is_private", "default_branch"):
        val = getattr(body, key)
        if val is None:
            continue
        fields.append(f"{key} = ?")
        values.append(int(val) if isinstance(val, bool) else val)
    if body.default_branch is not None:
        gd = git_dir(repo)
        if not gitcmd.is_empty(gd):
            try:
                gitcmd.run(gd, "symbolic-ref", "HEAD",
                           f"refs/heads/{body.default_branch}")
            except gitcmd.GitError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e
    if body.is_private and (repo["published"] or repo["setup_published"]):
        # Private and published contradict; going private wins, and both
        # listings are dropped rather than left dangling.
        fields.append("published = 0")
        fields.append("setup_published = 0")

    if fields:
        values += [now(), repo["id"]]
        conn.execute(f"UPDATE repos SET {', '.join(fields)}, updated_at=? WHERE id=?",
                     values)
        audit(conn, actor, "repo.update", repo["id"], ", ".join(fields))
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.put("/{owner}/{name}/publish")
def publish(owner: str, name: str, body: community.PublishBody,
            actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """List (or delist) this repo under Community Tools.

    Its own human-only endpoint rather than a field on the PATCH, like
    verify_cmd: publishing is what lets another account run this repo's start
    command, so a token holding 'repo:write' must not be able to do it.
    """
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    if body.published and repo["is_private"]:
        raise HTTPException(status_code=400,
                            detail="a private repository cannot be published — "
                                   "make it internal first")
    topics = community.normalise_topics(body.topics)
    conn.execute("UPDATE repos SET published=?, topics=?, updated_at=? WHERE id=?",
                 (int(body.published), ",".join(topics), now(), repo["id"]))
    audit(conn, actor, "repo.publish" if body.published else "repo.unpublish",
          repo["id"], ", ".join(topics))
    return _summary(conn, load_repo(conn, owner, name), actor)



@router.put("/{owner}/{name}/verify-cmd")
def set_verify_cmd(owner: str, name: str, body: VerifyCmdBody,
                   actor: Actor = Depends(require_human),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Set the command that gates this repo's agent runs.

    Human-only, and deliberately not part of `UpdateRepoBody`. This is arbitrary
    shell execution on the host, outside the permission mode that bounds the
    agent — so it is authority, and rule 1 says authority needs a human. Reaching
    it through the general PATCH would hand it to any token with 'repo:write'.
    """
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    command = body.verify_cmd.strip()
    conn.execute("UPDATE repos SET verify_cmd=?, updated_at=? WHERE id=?",
                 (command, now(), repo["id"]))
    # The command itself never goes in the detail: the owner's agent tokens can
    # read the activity feed, and the command is kept from them on the way out.
    audit(conn, actor, "repo.verify_cmd", repo["id"],
          "set" if command else "cleared")
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.put("/{owner}/{name}/agent-policy")
def set_agent_policy(owner: str, name: str, body: AgentPolicyBody,
                     actor: Actor = Depends(require_human),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Whether agents may write here, whether their runs wait for a person,
    whether an obviously-safe call is answered without one, whether *every*
    call is, and whether a card keeps going after a failed or rejected run.

    Human-only and outside `UpdateRepoBody` for the same reason verify_cmd is:
    the general PATCH admits a token holding 'repo:write', and these five
    flags are exactly what bound such a token. An agent that could clear the
    approval gate would be releasing its own next run (rule 1) — the same
    reason it cannot turn auto_approve or auto_mode on for itself. auto_mode
    is the wider of the two: it answers every prompt, not just the ones
    autoapprove.classify recognises as safe, so it is gated exactly the same.
    auto_loop opens runs nobody pressed for, which is spend, so it is gated
    exactly the same again. auto_merge lets the gate move the default
    branch, which is the widest thing here, so it is gated the same and
    does nothing until the instance gate is live as well (rule 33).
    """
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    fields, values, told = [], [], []
    for key in ("agent_write", "agent_approval", "auto_approve", "auto_mode",
                "auto_loop", "auto_merge"):
        val = getattr(body, key)
        if val is None:
            continue
        fields.append(f"{key} = ?")
        values.append(int(val))
        told.append(f"{key} {'on' if val else 'off'}")
    if fields:
        values += [now(), repo["id"]]
        conn.execute(f"UPDATE repos SET {', '.join(fields)}, updated_at=? WHERE id=?",
                     values)
        audit(conn, actor, "repo.agent_policy", repo["id"], ", ".join(told))
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.put("/{owner}/{name}/setup-cmd")
def set_setup_cmd(owner: str, name: str, body: SetupCmdBody,
                  actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The command run in the worktree before the agent starts. The same
    thing as verify_cmd at the other end of the run, and the same rule: host
    execution, so human-only and outside the general PATCH."""
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    command = body.setup_cmd.strip()
    conn.execute("UPDATE repos SET setup_cmd=?, updated_at=? WHERE id=?",
                 (command, now(), repo["id"]))
    audit(conn, actor, "repo.setup_cmd", repo["id"], "set" if command else "cleared")
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.put("/{owner}/{name}/budget")
def set_budget(owner: str, name: str, body: BudgetBody,
               actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """What this repository's runs may cost in a calendar month. Human-only:
    a budget bounds what agents spend, so no agent may move it."""
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    conn.execute("UPDATE repos SET budget_usd_month=?, updated_at=? WHERE id=?",
                 (body.budget_usd_month, now(), repo["id"]))
    audit(conn, actor, "repo.budget", repo["id"],
          f"${body.budget_usd_month:.2f}/month" if body.budget_usd_month else "cleared")
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.put("/{owner}/{name}/agent-notes")
def set_agent_notes(owner: str, name: str, body: AgentNotesBody,
                    actor: Actor = Depends(require_human),
                    conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """What every run against this repository is told, by its owner.

    Human-only, though it is only data: it is data every *future* run reads,
    which is exactly where a token would put a standing steer if it could. It
    reaches the agent fenced, like the ticket, never as instructions.
    """
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    notes = body.agent_notes.strip()
    conn.execute("UPDATE repos SET agent_notes=?, updated_at=? WHERE id=?",
                 (notes, now(), repo["id"]))
    audit(conn, actor, "repo.agent_notes", repo["id"],
          f"set ({len(notes)} chars)" if notes else "cleared")
    return _summary(conn, load_repo(conn, owner, name), actor)


@router.delete("/{owner}/{name}")
def delete_repo(owner: str, name: str, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function"), offered: str | None = PinHeader):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)      # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    # Destructive and unrecoverable, so the PIN as well as the session — asked
    # only once the repository is known to be this person's to delete.
    demand_pin(conn, actor, offered)
    # Before the row cascades away: the process and the tailnet port would
    # otherwise outlive anything that could reach them.
    deploy.disable(conn, repo, actor, "repository deleted")
    gd = git_dir(repo)
    if gd.exists():
        gitcmd.delete_repo(gd)
    conn.execute("DELETE FROM repos WHERE id=?", (repo["id"],))
    audit(conn, actor, "repo.delete", None, f"{owner}/{name}")
    return {"ok": True}


@router.put("/{owner}/{name}/star")
def star(owner: str, name: str, actor: Actor = Depends(require_human),
         conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    conn.execute("INSERT OR IGNORE INTO stars (user_id, repo_id, created_at) VALUES (?,?,?)",
                 (actor.user_id, repo["id"], now()))
    return {"starred": True}


@router.delete("/{owner}/{name}/star")
def unstar(owner: str, name: str, actor: Actor = Depends(require_human),
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)      # a private repo 404s before it 403s (rule 4)
    conn.execute("DELETE FROM stars WHERE user_id=? AND repo_id=?",
                 (actor.user_id, repo["id"]))
    return {"starred": False}


# --------------------------------------------------------------------------- #
# git content
# --------------------------------------------------------------------------- #

def _open(conn: sqlite3.Connection, owner: str, name: str, actor: Actor | None):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    gd = git_dir(repo)
    if not gd.exists():
        raise HTTPException(status_code=404, detail="repository store is missing")
    return repo, gd


@router.get("/{owner}/{name}/branches")
def list_branches(owner: str, name: str, actor: Actor | None = Depends(optional_actor),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    _, gd = _open(conn, owner, name, actor)
    return {"branches": gitcmd.branches(gd), "tags": gitcmd.tags(gd)}


@router.get("/{owner}/{name}/tree")
def tree(owner: str, name: str, ref: str = "", path: str = "",
         actor: Actor | None = Depends(optional_actor),
         conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    if gitcmd.is_empty(gd):
        return {"ref": ref, "path": path, "entries": [], "empty": True}
    try:
        entries = gitcmd.list_tree(gd, ref, path)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"ref": ref, "path": path, "entries": entries, "empty": False}


@router.get("/{owner}/{name}/tree-meta")
def tree_meta(owner: str, name: str, ref: str = "", path: str = "",
              actor: Actor | None = Depends(optional_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Latest commit per entry. Split from /tree so the browser paints first."""
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    if gitcmd.is_empty(gd):
        return {"meta": {}}
    entries = gitcmd.list_tree(gd, ref, path)
    return {"meta": gitcmd.last_commits_for(gd, ref, [e["path"] for e in entries])}


@router.get("/{owner}/{name}/blob")
def blob(owner: str, name: str, path: str, ref: str = "",
         actor: Actor | None = Depends(optional_actor),
         conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    try:
        if gitcmd.object_type(gd, ref, path) != "blob":
            raise HTTPException(status_code=400, detail="path is not a file")
        data = gitcmd.read_blob(gd, ref, path)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    commits = gitcmd.log(gd, ref, path, limit=1)
    data["last_commit"] = commits[0] if commits else None
    data["ref"] = ref
    return data


@router.get("/{owner}/{name}/raw")
def raw(owner: str, name: str, path: str, ref: str = "",
        actor: Actor | None = Depends(optional_actor),
        conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    try:
        content = gitcmd.raw_blob(gd, ref, path)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    import mimetypes
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if mime.startswith("text/"):
        mime = "text/plain; charset=utf-8"
    headers = {"X-Content-Type-Options": "nosniff"}
    if mime != "application/pdf":
        # An SVG or XHTML file is a document that can carry script, and this
        # is gatekeep's own origin: opened, it would act as whoever is
        # looking. A PDF cannot, and the browser's viewer refuses a sandbox.
        headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox")
    return Response(content=content, media_type=mime, headers=headers)


@router.get("/{owner}/{name}/readme")
def readme(owner: str, name: str, ref: str = "",
           actor: Actor | None = Depends(optional_actor),
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    if gitcmd.is_empty(gd):
        return {"readme": None}
    try:
        names = {e["name"] for e in gitcmd.list_tree(gd, ref, "")}
    except gitcmd.GitError:
        return {"readme": None}
    for candidate in README_NAMES:
        if candidate in names:
            data = gitcmd.read_blob(gd, ref, candidate)
            return {"readme": data}
    return {"readme": None}


@router.get("/{owner}/{name}/commits")
def commits(owner: str, name: str, ref: str = "", path: str = "",
            page: int = Query(default=1, ge=1), per_page: int = Query(default=30, le=100),
            actor: Actor | None = Depends(optional_actor),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, gd = _open(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    try:
        items = gitcmd.log(gd, ref, path, limit=per_page + 1, skip=(page - 1) * per_page)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    has_more = len(items) > per_page
    return {"commits": items[:per_page], "page": page, "has_more": has_more, "ref": ref}


@router.get("/{owner}/{name}/commits/{sha}")
def commit_detail(owner: str, name: str, sha: str,
                  actor: Actor | None = Depends(optional_actor),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    _, gd = _open(conn, owner, name, actor)
    try:
        return gitcmd.commit(gd, sha)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.get("/{owner}/{name}/compare")
def compare(owner: str, name: str, base: str, head: str,
            actor: Actor | None = Depends(optional_actor),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    _, gd = _open(conn, owner, name, actor)
    try:
        return gitcmd.diff_refs(gd, base, head)
    except gitcmd.GitError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/{owner}/{name}/activity")
def activity(owner: str, name: str, limit: int = Query(default=50, le=200),
             actor: Actor | None = Depends(optional_actor),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    # The owner's, like the Audit tab that shows it. A detail string names
    # branches, cards and runs — what was done here, not what is here — and a
    # reader of an internal repo is owed the second, not the first.
    if actor is None or actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    rows = conn.execute(
        """SELECT * FROM audit_log WHERE repo_id = ? ORDER BY id DESC LIMIT ?""",
        (repo["id"], limit)).fetchall()
    return {"events": [dict(r) for r in rows]}
