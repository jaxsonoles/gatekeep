"""Phone notifications: the instance's bot, and each account's own link to it.

Everything here is human-only. Linking a phone and setting a PIN together
create a new way to approve a run, which is exactly the class of thing rule 1
keeps away from a token; the bot itself is an admin's to set, like an account.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import notify
from ..auth import Actor, require_admin, require_human
from ..db import get_db

router = APIRouter(prefix="/api", tags=["notify"])


class ServerNotifyBody(BaseModel):
    # None leaves a field alone; '' clears it.
    bot_token: str | None = Field(default=None, max_length=200)
    base_url: str | None = Field(default=None, max_length=300)


class EventsBody(BaseModel):
    events: dict[str, bool]


class PinBody(BaseModel):
    pin: str = Field(min_length=4, max_length=8)


def _bad(exc: notify.NotifyError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# admin: the bot
# --------------------------------------------------------------------------- #

@router.get("/server/notify")
def server_notify(actor: Actor = Depends(require_admin),
                  conn: sqlite3.Connection = Depends(get_db)):
    return notify.server_json(conn)


@router.put("/server/notify")
def set_server_notify(body: ServerNotifyBody, actor: Actor = Depends(require_admin),
                      conn: sqlite3.Connection = Depends(get_db)):
    try:
        if body.bot_token is not None:
            notify.configure_telegram(conn, actor, body.bot_token)
        if body.base_url is not None:
            notify.set_base_url(conn, actor, body.base_url)
    except notify.NotifyError as exc:
        raise _bad(exc)
    return notify.server_json(conn)


# --------------------------------------------------------------------------- #
# each account: its phone
# --------------------------------------------------------------------------- #

@router.get("/notify")
def my_notify(actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db)):
    return notify.user_json(conn, actor.user_id)


@router.post("/notify/telegram/link")
def link_telegram(actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db)):
    try:
        return notify.start_link(conn, actor)
    except notify.NotifyError as exc:
        raise _bad(exc)


@router.delete("/notify/telegram")
def unlink_telegram(actor: Actor = Depends(require_human),
                    conn: sqlite3.Connection = Depends(get_db)):
    notify.unlink(conn, actor)
    return notify.user_json(conn, actor.user_id)


@router.patch("/notify")
def set_events(body: EventsBody, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db)):
    try:
        notify.set_events(conn, actor, body.events)
    except notify.NotifyError as exc:
        raise _bad(exc)
    return notify.user_json(conn, actor.user_id)


@router.put("/notify/pin")
def set_pin(body: PinBody, actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db)):
    try:
        notify.set_pin(conn, actor, body.pin)
    except notify.NotifyError as exc:
        raise _bad(exc)
    return notify.user_json(conn, actor.user_id)


@router.delete("/notify/pin")
def clear_pin(actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db)):
    notify.clear_pin(conn, actor)
    return notify.user_json(conn, actor.user_id)


@router.post("/notify/test", status_code=201)
def send_test(actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db)):
    try:
        return {"id": notify.emit_test(conn, actor)}
    except notify.NotifyError as exc:
        raise _bad(exc)
