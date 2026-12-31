from __future__ import annotations

import socket
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import config, deploy, hostaccount, pin, roles as rolelib, worker
from ..auth import (SESSION_COOKIE, Actor, LinkConflict, anonymous_ok_actor,
                    audit, create_session, destroy_session, hash_password,
                    require_human, user_for_account, verify_password)
from ..db import get_db


router = APIRouter(prefix="/api", tags=["auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


def _user_json(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "username": row["username"], "email": row["email"],
            "display_name": row["display_name"] or row["username"],
            "accent": row["accent"], "is_admin": bool(row["is_admin"]),
            "disabled": bool(row["disabled"]),
            "must_change_password": bool(row["must_change_password"])
                                    and not config.system_auth(),
            "os_user": row["os_user"],
            "created_at": row["created_at"]}


def _invalid() -> HTTPException:
    return HTTPException(status_code=401, detail="invalid username or password")


def _password_login(conn: sqlite3.Connection, body: LoginBody) -> sqlite3.Row:
    if hostaccount.throttled(body.username):
        raise HTTPException(status_code=429,
                            detail="too many failed attempts — wait a few minutes")
    row = conn.execute("SELECT * FROM users WHERE username = ?",
                       (body.username,)).fetchone()
    # A disabled account gets the same answer as a wrong password: whether a
    # username exists is not something the login form should confirm.
    if (row is None or row["disabled"]
            or not verify_password(body.password, row["password_hash"])):
        hostaccount.record_failure(body.username)
        raise _invalid()
    hostaccount.forget(body.username)
    return row


def _system_login(conn: sqlite3.Connection, body: LoginBody) -> sqlite3.Row:
    """Sign in as an account on this server.

    The order is deliberate. Root and system accounts are refused before PAM is
    ever asked, with the answer a wrong password gets, so the form cannot be
    used to find out which daemons this machine has. One thing is said before
    the password is checked — that gatekeep may not act as the account — because
    until that is fixed there is no way to check the password at all. The rest
    waits until the password has proved who is asking.
    """
    name = body.username.strip()
    if hostaccount.throttled(name):
        raise HTTPException(status_code=429,
                            detail="too many failed attempts — wait a few minutes")
    account = hostaccount.lookup(name)
    if account is None or account.uid == 0 or account.uid < config.MIN_UID:
        hostaccount.record_failure(name)
        raise _invalid()
    if not hostaccount.can_act_as(account):
        raise HTTPException(status_code=403, detail=hostaccount.not_permitted(account))
    if not hostaccount.verify(account, body.password):
        raise _invalid()
    reason = hostaccount.refusal(account)
    if reason:
        raise HTTPException(status_code=403, detail=reason)
    try:
        row = user_for_account(conn, account)
    except LinkConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if row["disabled"]:
        raise HTTPException(status_code=403, detail="this account is disabled in gatekeep")
    rolelib.seed_roles(conn)
    return row



@router.post("/login")
def login(body: LoginBody, response: Response,
          conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = (_system_login if config.system_auth() else _password_login)(conn, body)
    token = create_session(conn, row["id"])

    response.set_cookie(
        SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=config.SESSION_TTL_DAYS * 86400, path="/",
    )
    return {"user": _user_json(row)}


@router.post("/logout")
def logout(request: Request, response: Response,
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        destroy_session(conn, token)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.post("/password")
def change_password(body: PasswordBody, actor: Actor = Depends(require_human),
                    conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Your own password. The current one is required even though you are
    signed in — a session left open on a shared screen must not be enough."""
    if config.system_auth():
        raise HTTPException(status_code=400,
                            detail="your password is your server account's — change it with passwd")
    row = conn.execute("SELECT * FROM users WHERE id = ?", (actor.user_id,)).fetchone()
    if not verify_password(body.current_password, row["password_hash"]):
        raise HTTPException(status_code=403, detail="current password is wrong")
    if body.new_password == config.DEFAULT_PASSWORD:
        raise HTTPException(status_code=400, detail="that is the shipped default password")
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
        (hash_password(body.new_password), actor.user_id))
    audit(conn, actor, "user.password_set", detail="by the user")
    return {"ok": True}


@router.get("/me")
def me(actor: Actor | None = Depends(anonymous_ok_actor),
       conn: sqlite3.Connection = Depends(get_db, scope="function")):

    # Before sign-in too: the form has to know whose password it is asking for.
    server = {"auth": config.AUTH_MODE, "host": socket.gethostname()}
    if actor is None:
        return {"user": None, "actor": None, "worker": False, **server}
    row = conn.execute("SELECT * FROM users WHERE id = ?", (actor.user_id,)).fetchone()
    # The header says whether a dispatched run will actually be picked up, so
    # the answer rides along with the session rather than on public /health.
    # The PIN's state rides along too: a page decides from it whether to ask
    # for the PIN or send the person to set one, before it makes the request.
    return {"user": _user_json(row) if row else None, "actor": actor.as_json(),
            "worker": worker.enabled(conn),
            "deploy": deploy.instance_enabled(conn),
            "pin": pin.status(conn, actor.user_id) if actor.kind == "user" else None,
            **server}
