from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import pin
from ..auth import Actor, require_human
from ..db import get_db

router = APIRouter(prefix="/api", tags=["pin"])


class Proof(BaseModel):
    """One of the two, or neither for a first PIN. Whichever is sent is checked;
    the page sends only the one the person filled in."""
    current_pin: str | None = Field(default=None, max_length=8)
    password: str | None = Field(default=None, max_length=256)


class PinBody(Proof):
    pin: str = Field(min_length=4, max_length=8)


def _bad(exc: pin.PinError) -> HTTPException:
    if isinstance(exc, pin.Throttled):
        return HTTPException(status_code=429, detail=str(exc))
    if isinstance(exc, pin.WrongProof):
        return HTTPException(status_code=403, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/pin")
def my_pin(actor: Actor = Depends(require_human),
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return pin.status(conn, actor.user_id)


@router.put("/pin")
def set_pin(body: PinBody, actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    try:
        pin.set_pin(conn, actor, body.pin, current_pin=body.current_pin,
                    password=body.password)
    except pin.PinError as exc:
        raise _bad(exc)
    return pin.status(conn, actor.user_id)


@router.post("/pin/clear")
def clear_pin(body: Proof, actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    try:
        pin.clear(conn, actor, current_pin=body.current_pin, password=body.password)
    except pin.PinError as exc:
        raise _bad(exc)
    return pin.status(conn, actor.user_id)
