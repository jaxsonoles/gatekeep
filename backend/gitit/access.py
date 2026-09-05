"""Repo lookup plus the read/write rules shared by every router."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import gitcmd
from .auth import Actor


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
    if not repo["is_private"]:
        return
    if actor is None:
        raise HTTPException(status_code=404, detail="repository not found")
    if actor.user_id != repo["owner_id"] or not actor.may_touch_repo(repo["id"]):
        raise HTTPException(status_code=404, detail="repository not found")
    if actor.kind == "agent" and not actor.can("repo:read"):
        raise HTTPException(status_code=403, detail="token is missing 'repo:read'")


def check_write(repo: sqlite3.Row, actor: Actor, scope: str = "repo:write") -> None:
    if actor.user_id != repo["owner_id"]:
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
              actor: Actor | None = None) -> dict[str, Any]:
    """Serialize a repo. `verify_cmd` is owner-only — it is a local shell command
    and can name paths that a reader of a public repo has no business seeing."""
    data = {
        "id": repo["id"],
        "name": repo["name"],
        "owner": repo["owner_name"],
        "full_name": f"{repo['owner_name']}/{repo['name']}",
        "description": repo["description"],
        "default_branch": repo["default_branch"],
        "is_private": bool(repo["is_private"]),
        "agent_write": bool(repo["agent_write"]),
        "agent_approval": bool(repo["agent_approval"]),
        "created_at": repo["created_at"],
        "updated_at": repo["updated_at"],
    }
    # kind == 'user' matters: an agent Actor carries its *owner's* user_id, so
    # comparing ids alone would hand the command to every token the owner minted.
    if (actor is not None and actor.kind == "user"
            and actor.user_id == repo["owner_id"]):
        data["verify_cmd"] = repo["verify_cmd"]
    if extra:
        data.update(extra)
    return data


def next_number(conn: sqlite3.Connection, table: str, repo_id: int) -> int:
    """Issues and pulls share one counter per repo, like GitHub."""
    a = conn.execute("SELECT COALESCE(MAX(number),0) FROM issues WHERE repo_id=?",
                     (repo_id,)).fetchone()[0]
    b = conn.execute("SELECT COALESCE(MAX(number),0) FROM pulls WHERE repo_id=?",
                     (repo_id,)).fetchone()[0]
    return max(a, b) + 1
