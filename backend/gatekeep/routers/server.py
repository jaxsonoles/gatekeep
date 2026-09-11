"""Instance controls an admin works from the app. The worker switch is the one
that starts spending: turning it on executes every queued run on the box, as
each run's owner, so it is admin-only and asks for the PIN as well."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from .. import worker
from ..auth import Actor, require_admin
from ..db import get_db
from ..pin import require_pin

router = APIRouter(prefix="/api/server", tags=["server"])


class WorkerBody(BaseModel):
    enabled: bool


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
