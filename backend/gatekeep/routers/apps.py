"""New app, the app page, its secrets and its Deploy button.

Human-only throughout, and not a scope. Creating an app names agents and
starts a run on the owner's Claude Code, a secret is the owner's credential
for someone else's service, and Deploy puts a process on the tailnet: each is
authority an agent must never grant itself (rule 1). Deploy asks for the PIN
after the repository's own 404, the ownership check and every refusal.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import apps, deploy, gitcmd
from ..access import check_read, load_repo, repo_json
from ..auth import Actor, require_human
from ..db import get_db
from ..pin import PinHeader, demand as demand_pin

router = APIRouter(prefix="/api", tags=["apps"])


class NewAppBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    idea: str = Field(min_length=1, max_length=2000)
    is_private: bool = True

    @field_validator("name")
    @classmethod
    def _valid(cls, v: str) -> str:
        if not gitcmd.NAME_RE.match(v):
            raise ValueError("must start alphanumeric; letters, digits, . _ - only")
        return v


class SecretBody(BaseModel):
    value: str = Field(min_length=1, max_length=4000)


def _owned(conn: sqlite3.Connection, owner: str, name: str, actor: Actor) -> sqlite3.Row:
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    return repo


def _view(conn: sqlite3.Connection, repo: sqlite3.Row) -> dict:
    pull = apps.waiting_pull(conn, repo)
    if pull is not None:
        pull = {k: v for k, v in pull.items() if k != "row"}
    card = conn.execute(
        """SELECT c.number, c.stage, bc.role AS column_role, r.status AS run_status,
                  r.id AS run_id
           FROM cards c JOIN boards b ON b.id = c.board_id
           JOIN board_columns bc ON bc.id = c.column_id
           LEFT JOIN agent_runs r ON r.id = c.run_id
           WHERE b.repo_id=? ORDER BY c.id DESC LIMIT 1""", (repo["id"],)).fetchone()
    return {
        "is_app": bool(repo["is_app"]),
        "needs": apps.needs(conn, repo),
        "pull": pull,
        "card": dict(card) if card is not None else None,
        "deploy": deploy.to_json(deploy.get(conn, repo["id"]), True),
        "refusal": apps.deploy_refusal(conn, repo),
    }


@router.post("/apps", status_code=201)
def new_app(body: NewAppBody, actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    if conn.execute("SELECT 1 FROM repos WHERE owner_id=? AND name=?",
                    (actor.user_id, body.name)).fetchone():
        raise HTTPException(status_code=409, detail="you already have a repo by that name")
    try:
        repo, run, note = apps.create(conn, actor, body.name, body.idea, body.is_private)
    except gitcmd.GitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"repo": repo_json(repo, None, actor),
            "run_id": run["id"] if run is not None else None, "note": note}


@router.get("/repos/{owner}/{name}/app")
def app_state(owner: str, name: str, actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return _view(conn, _owned(conn, owner, name, actor))


@router.put("/repos/{owner}/{name}/env/{key}")
def set_secret(owner: str, name: str, key: str, body: SecretBody,
               actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Write-only: the answer is the page, and the page carries names."""
    repo = _owned(conn, owner, name, actor)
    try:
        apps.set_secret(conn, repo, actor, key, body.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # A running deployment reads its environment at start, so a new key takes
    # effect only on a fresh start.
    row = deploy.get(conn, repo["id"])
    if row is not None and row["enabled"]:
        deploy.redeploy_now(conn, repo, actor)
    return _view(conn, repo)


@router.delete("/repos/{owner}/{name}/env/{key}")
def delete_secret(owner: str, name: str, key: str,
                  actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = _owned(conn, owner, name, actor)
    if not apps.delete_secret(conn, repo, actor, key):
        raise HTTPException(status_code=404, detail="no such secret")
    return _view(conn, repo)


@router.post("/repos/{owner}/{name}/app/deploy")
def deploy_app(owner: str, name: str, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               offered: str | None = PinHeader):
    """Merge the waiting pull and turn the deployment on: one act, one PIN."""
    repo = _owned(conn, owner, name, actor)
    why = apps.deploy_refusal(conn, repo)
    if why:
        raise HTTPException(status_code=409, detail=why)
    demand_pin(conn, actor, offered)
    try:
        merged = apps.deploy_app(conn, repo, actor)
    except gitcmd.MergeConflict as exc:
        raise HTTPException(status_code=409, detail=(
            "the pull has conflicts with main that must be resolved before it can "
            "deploy: " + ", ".join(exc.files))) from exc
    except (gitcmd.GitError, RuntimeError, deploy.tailnet.TailnetError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    out = _view(conn, repo)
    out["merged"] = merged
    return out
