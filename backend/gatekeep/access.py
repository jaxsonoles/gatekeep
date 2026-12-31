"""Repo lookup plus the read/write rules shared by every router."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import config, gitcmd
from .auth import Actor
from .db import now


def _sandbox_available() -> bool:
    from . import preview       # preview imports gitcmd and db; not this module
    return preview.sandbox_available()


def _deploy_json(conn: sqlite3.Connection, repo: sqlite3.Row, owner_view: bool) -> dict[str, Any]:
    from . import deploy        # same reason: deploy imports preview
    row = deploy.get(conn, repo["id"])
    reason = deploy.refusal(conn, repo) if owner_view else None
    return deploy.to_json(row, owner_view, reason)



def load_repo(conn: sqlite3.Connection, owner: str, name: str) -> sqlite3.Row:
    row = conn.execute(
        """SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
           FROM repos r JOIN users u ON u.id = r.owner_id
           WHERE u.username = ? AND r.name = ?""",
        (owner, name),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="repository not found")
    return row


def git_dir(repo: sqlite3.Row) -> Path:
    return gitcmd.repo_path(repo["owner_name"], repo["name"])


def check_read(repo: sqlite3.Row, actor: Actor | None) -> None:
    """Who may see a repo.

    A repo that is not private is internal: every signed-in *person* on this
    instance can read it. An agent's world stays its owner's — a token minted
    before a neighbour published something must not have grown to cover it
    (rules 1 and 3), so an agent reads only its owner's repos, and only with
    'repo:read'. Anonymous only gets here with REQUIRE_LOGIN off, and then
    sees non-private repos as before.
    """
    if actor is None:
        if repo["is_private"]:
            raise HTTPException(status_code=404, detail="repository not found")
        return
    if actor.kind == "agent":
        if actor.user_id != repo["owner_id"] or not actor.may_touch_repo(repo["id"]):
            raise HTTPException(status_code=404, detail="repository not found")
        if not actor.can("repo:read"):
            raise HTTPException(status_code=403, detail="token is missing 'repo:read'")
        return
    if repo["is_private"] and actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=404, detail="repository not found")


def check_participate(repo: sqlite3.Row, actor: Actor) -> bool:
    """Filing an issue on a repo you can read but do not own.

    Returns whether the actor is the owner, so the caller can keep the owner's
    full path. A visitor has to be a signed-in person: an agent Actor carries
    its *owner's* user_id, so anything looser would let every token an account
    minted file into a stranger's repo (the trap repo_json calls out).
    """
    check_read(repo, actor)
    if actor.user_id == repo["owner_id"]:
        return True
    if actor.kind != "user":
        raise HTTPException(status_code=403, detail="not your repository")
    return False



def check_write(repo: sqlite3.Row, actor: Actor, scope: str = "repo:write") -> None:
    if actor.user_id != repo["owner_id"]:
        if repo["is_private"]:       # a 403 would say it exists (rule 4)
            raise HTTPException(status_code=404, detail="repository not found")
        raise HTTPException(status_code=403, detail="not your repository")
    if actor.kind == "agent":
        if not actor.may_touch_repo(repo["id"]):
            raise HTTPException(status_code=403,
                                detail="token is pinned to a different repository")
        if not actor.can(scope):
            raise HTTPException(status_code=403,
                                detail=f"token is missing the '{scope}' scope")
        if not repo["agent_write"]:
            raise HTTPException(status_code=403,
                                detail="agent writes are disabled on this repository")


def repo_json(repo: sqlite3.Row, extra: dict[str, Any] | None = None,
              actor: Actor | None = None,
              conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Serialize a repo. `verify_cmd` and `preview_cmd` are owner-only — they are
    local shell commands and can name paths that a reader of a public repo has
    no business seeing. With `conn`, the deployment's state rides along; a light
    listing skips it."""
    data = {
        "id": repo["id"],
        "name": repo["name"],
        "owner": repo["owner_name"],
        "full_name": f"{repo['owner_name']}/{repo['name']}",
        "description": repo["description"],
        "default_branch": repo["default_branch"],
        "is_private": bool(repo["is_private"]),
        "is_app": bool(repo["is_app"]),
        "published": bool(repo["published"]),
        "topics": [t for t in repo["topics"].split(",") if t],
        "agent_write": bool(repo["agent_write"]),

        "agent_approval": bool(repo["agent_approval"]),
        "auto_approve": bool(repo["auto_approve"]),
        "auto_mode": bool(repo["auto_mode"]),
        "auto_loop": bool(repo["auto_loop"]),
        "auto_merge": bool(repo["auto_merge"]),
        "created_at": repo["created_at"],
        "updated_at": repo["updated_at"],
    }
    # kind == 'user' matters: an agent Actor carries its *owner's* user_id, so
    # comparing ids alone would hand the command to every token the owner minted.
    owner_view = (actor is not None and actor.kind == "user"
                  and actor.user_id == repo["owner_id"])
    if owner_view:
        data["verify_cmd"] = repo["verify_cmd"]
        data["preview_cmd"] = repo["preview_cmd"]
        data["agent_notes"] = repo["agent_notes"]
        data["setup_cmd"] = repo["setup_cmd"]
        data["budget_usd_month"] = repo["budget_usd_month"]
        data["setup_published"] = bool(repo["setup_published"])
        data["setup_topics"] = [t for t in repo["setup_topics"].split(",") if t]
    # Whether the button is worth drawing, without the command behind it. For
    # a visitor that means published, and a sandbox this host can build.
    data["can_quick_start"] = bool(repo["preview_cmd"]) and (
        owner_view or (
            actor is not None and actor.kind == "user"
            and bool(repo["published"]) and not repo["is_private"]
            and config.PREVIEW_SANDBOX != "off" and _sandbox_available()))
    # Where the deployed app is, computed here like can_quick_start so the
    # page never guesses: the address only while it is running.
    data["deploy"] = _deploy_json(conn, repo, owner_view) if conn is not None else None
    if extra:

        data.update(extra)
    return data


def create_pull_row(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor,
                    title: str, body: str, head: str, base: str) -> sqlite3.Row:
    """Insert one pull. Shared by the router and the worker so an agent-opened
    pull is the same object as a hand-opened one, numbered the same way.

    Callers wrap this in @retry_on_conflict: the number comes from MAX+1 over
    two tables, so two writers racing can pick the same one (rule 8).
    """
    from .auth import audit
    ts = now()
    number = next_number(conn, "pulls", repo["id"])
    conn.execute(
        """INSERT INTO pulls (repo_id, number, title, body, state, head_branch,
                              base_branch, author_id, author_kind, author_name,
                              created_at, updated_at)
           VALUES (?,?,?,?, 'open', ?,?,?,?,?,?,?)""",
        (repo["id"], number, title, body, head, base,
         actor.user_id if actor.kind == "user" else None, actor.kind, actor.name,
         ts, ts))
    audit(conn, actor, "pull.open", repo["id"], f"#{number} {head} -> {base}")
    return conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                        (repo["id"], number)).fetchone()


def next_number(conn: sqlite3.Connection, table: str, repo_id: int) -> int:
    """Issues and pulls share one counter per repo, like GitHub."""
    a = conn.execute("SELECT COALESCE(MAX(number),0) FROM issues WHERE repo_id=?",
                     (repo_id,)).fetchone()[0]
    b = conn.execute("SELECT COALESCE(MAX(number),0) FROM pulls WHERE repo_id=?",
                     (repo_id,)).fetchone()[0]
    return max(a, b) + 1
