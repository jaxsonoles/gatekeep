"""The Deploy to tailnet switch, per repository.

Human-only throughout, and not a scope: turning a deployment on puts a
process on the host and a port on the tailnet, which is exactly the kind of
authority an agent must never be able to grant itself (rule 1). On asks for
the PIN as well, after the repository's own 404 and ownership checks, and
after every refusal — a refusal never prompts. Off is one press.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .. import deploy, preview
from ..access import check_read, load_repo
from ..auth import Actor, optional_actor, require_human
from ..db import get_db
from ..pin import PinHeader, demand as demand_pin

router = APIRouter(prefix="/api/repos", tags=["deploy"])


class SwitchBody(BaseModel):
    enabled: bool


def _owned(conn: sqlite3.Connection, owner: str, name: str, actor: Actor) -> sqlite3.Row:
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    return repo


def _view(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor | None) -> dict:
    owner_view = (actor is not None and actor.kind == "user"
                  and actor.user_id == repo["owner_id"])
    row = deploy.get(conn, repo["id"])
    reason = deploy.refusal(conn, repo) if owner_view else None
    return deploy.to_json(row, owner_view, reason)


@router.get("/{owner}/{name}/deploy")
def deploy_state(owner: str, name: str, actor: Actor | None = Depends(optional_actor),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    return _view(conn, repo, actor)


@router.put("/{owner}/{name}/deploy")
async def switch(owner: str, name: str, body: SwitchBody,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function"),
                 offered: str | None = PinHeader):
    repo = _owned(conn, owner, name, actor)
    if body.enabled:
        why = deploy.refusal(conn, repo)
        if why:
            raise HTTPException(status_code=409, detail=why)
        # Host execution plus a port every device on the tailnet can reach:
        # the PIN on top of the session, once the switch is known to be
        # this person's to flip (rule 21).
        demand_pin(conn, actor, offered)
        try:
            deploy.enable(conn, repo, actor)
        except (RuntimeError, deploy.tailnet.TailnetError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    else:
        # Stops a process and waits for it; off the event loop.
        await run_in_threadpool(deploy.disable, conn, repo, actor)
    return _view(conn, repo, actor)


@router.post("/{owner}/{name}/deploy/redeploy")
def redeploy(owner: str, name: str, actor: Actor = Depends(require_human),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = _owned(conn, owner, name, actor)
    row = deploy.get(conn, repo["id"])
    if row is None or not row["enabled"]:
        raise HTTPException(status_code=409, detail="this repository is not deployed")
    deploy.redeploy_now(conn, repo, actor)
    return _view(conn, repo, actor)


@router.get("/{owner}/{name}/deploy/log")
def deploy_log(owner: str, name: str, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               max_bytes: int = Query(default=16000, ge=256, le=262144)):
    """Owner-only, like a preview's: the output of an unsandboxed command can
    name local paths."""
    repo = _owned(conn, owner, name, actor)
    row = deploy.get(conn, repo["id"])
    if row is None:
        raise HTTPException(status_code=404, detail="this repository is not deployed")
    return {"log": preview.tail_log(row, max_bytes)}
