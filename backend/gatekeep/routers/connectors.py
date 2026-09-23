"""An account's connectors: the credentials it lends gatekeep, and nothing
a token can touch.

Every route here, the reads included, is `require_human`. A connector is a
person's own mailbox or API login; an agent that could list them could learn
what an automation may reach, and one that could write them could point a
step at a host of its choosing. Neither is a scope (rule 34). A stranger's
connector is a 404 before anything else is checked (rule 4).
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import connectors
from ..auth import Actor, require_human
from ..db import get_db

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


class ConnectorBody(BaseModel):
    kind: str
    name: str = Field(min_length=1, max_length=connectors.NAME_MAX)
    config: dict[str, Any] = Field(default_factory=dict)
    secret: dict[str, str] | None = None


class ConnectorPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=connectors.NAME_MAX)
    config: dict[str, Any] | None = None
    # None keeps the secret; a value replaces it whole; {} clears it.
    secret: dict[str, str] | None = None


def _owned(conn: sqlite3.Connection, actor: Actor, connector_id: int) -> sqlite3.Row:
    row = connectors.get(conn, actor.user_id, connector_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no such connector")
    return row


def _bad(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("")
def list_connectors(actor: Actor = Depends(require_human),
                    conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return {"connectors": [connectors.connector_json(conn, r)
                           for r in connectors.list_for(conn, actor.user_id)],
            "kinds": [{"kind": k, "label": connectors.KIND_LABELS[k],
                       "tools": list(connectors.TOOLS[k])} for k in connectors.KINDS]}


@router.post("", status_code=201)
def create_connector(body: ConnectorBody, actor: Actor = Depends(require_human),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    try:
        row = connectors.create(conn, actor, body.kind, body.name, body.config, body.secret)
    except ValueError as exc:
        raise _bad(exc) from exc
    return connectors.connector_json(conn, row)


@router.get("/{connector_id}")
def get_connector(connector_id: int, actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return connectors.connector_json(conn, _owned(conn, actor, connector_id))


@router.patch("/{connector_id}")
def edit_connector(connector_id: int, body: ConnectorPatch,
                   actor: Actor = Depends(require_human),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _owned(conn, actor, connector_id)
    try:
        row = connectors.update(conn, actor, row, name=body.name, config_=body.config,
                                secret=body.secret)
    except ValueError as exc:
        raise _bad(exc) from exc
    return connectors.connector_json(conn, row)


@router.delete("/{connector_id}", status_code=204)
def delete_connector(connector_id: int, actor: Actor = Depends(require_human),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    connectors.delete(conn, actor, _owned(conn, actor, connector_id))


@router.post("/{connector_id}/test")
def test_connector(connector_id: int, actor: Actor = Depends(require_human),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """One real call with the saved credential. The answer is a sentence,
    never the data: the page is asking whether it works, not what it holds."""
    row = _owned(conn, actor, connector_id)
    ok, detail = connectors.record_test(conn, actor, row)
    return {"ok": ok, "detail": detail,
            "connector": connectors.connector_json(conn, connectors.get(conn, actor.user_id,
                                                                        connector_id))}


@router.post("/{connector_id}/oauth/start")
def oauth_start(connector_id: int, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _owned(conn, actor, connector_id)
    try:
        return connectors.oauth_start(conn, actor, row)
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/{connector_id}/oauth/poll")
def oauth_poll(connector_id: int, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _owned(conn, actor, connector_id)
    got = connectors.oauth_poll(conn, actor, row)
    got["connector"] = connectors.connector_json(conn, connectors.get(conn, actor.user_id,
                                                                     connector_id))
    return got
