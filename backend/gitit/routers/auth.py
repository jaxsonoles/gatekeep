from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import config
from ..auth import (SESSION_COOKIE, Actor, create_session, current_actor,
                    destroy_session, optional_actor, verify_password)
from ..db import get_db

router = APIRouter(prefix="/api", tags=["auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def _user_json(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "username": row["username"], "email": row["email"],
            "display_name": row["display_name"] or row["username"],
            "accent": row["accent"], "is_admin": bool(row["is_admin"])}


@router.post("/login")
def login(body: LoginBody, response: Response,
          conn: sqlite3.Connection = Depends(get_db)):
    row = conn.execute("SELECT * FROM users WHERE username = ?",
                       (body.username,)).fetchone()
    if row is None or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="invalid username or password")
    token = create_session(conn, row["id"])
    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=config.SESSION_TTL_DAYS * 86400, path="/",
    )
    return {"user": _user_json(row)}


@router.post("/logout")
def logout(request: Request, response: Response,
           conn: sqlite3.Connection = Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        destroy_session(conn, token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(actor: Actor | None = Depends(optional_actor),
       conn: sqlite3.Connection = Depends(get_db)):
    if actor is None:
        return {"user": None, "actor": None, "worker": False}
    row = conn.execute("SELECT * FROM users WHERE id = ?", (actor.user_id,)).fetchone()
    # The header says whether a dispatched run will actually be picked up, so
    # the answer rides along with the session rather than on public /health.
    return {"user": _user_json(row) if row else None, "actor": actor.as_json(),
            "worker": config.WORKER_ENABLED}
