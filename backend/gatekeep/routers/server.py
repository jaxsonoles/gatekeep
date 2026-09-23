"""Instance controls an admin works from the app. The worker switch is the one
that starts spending: turning it on executes every queued run on the box, as
each run's owner, so it is admin-only and asks for the PIN as well."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import deploy, mergegate, worker
from ..auth import Actor, require_admin
from ..db import get_db
from ..pin import require_pin

router = APIRouter(prefix="/api/server", tags=["server"])


class WorkerBody(BaseModel):
    enabled: bool


class DeployBody(BaseModel):
    enabled: bool


class MergeGateBody(BaseModel):
    mode: str


@router.get("/worker")
def worker_state(actor: Actor = Depends(require_admin),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return worker.state(conn)


@router.put("/worker")
def set_worker(body: WorkerBody, admin: Actor = Depends(require_admin),
               actor: Actor = Depends(require_pin),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    worker.set_enabled(conn, actor, body.enabled)
    return worker.state(conn)


@router.get("/merge-gate")
def merge_gate_state(actor: Actor = Depends(require_admin),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The gate's mode and its newest decisions across every repository."""
    return mergegate.server_state(conn)


@router.put("/merge-gate")
def set_merge_gate(body: MergeGateBody, admin: Actor = Depends(require_admin),
                   actor: Actor = Depends(require_pin),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Dry run or live. Admin plus PIN, like the worker switch: live is the
    one setting that lets gatekeep move a default branch by itself, and it
    still needs each repository's own auto merge on (rule 33)."""
    try:
        mergegate.set_mode(conn, actor, body.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return mergegate.server_state(conn)


@router.get("/deploy")
def deploy_state(actor: Actor = Depends(require_admin),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return deploy.server_state(conn)


@router.put("/deploy")
def set_deploy(body: DeployBody, admin: Actor = Depends(require_admin),
               actor: Actor = Depends(require_pin),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The switch that lets a repository be put on the tailnet at all. Off
    starts nothing new and leaves what is running to its owner's switch."""
    deploy.set_instance_enabled(conn, actor, body.enabled)
    if body.enabled:
        deploy.poke()
    return deploy.server_state(conn)
