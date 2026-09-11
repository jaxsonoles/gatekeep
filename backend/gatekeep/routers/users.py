"""Accounts. Admin-only throughout, and a human admin at that (rule 1): an agent
token belongs to an account, and an account must never be able to mint another
through one of its tokens.

Nothing here deletes. users(id) cascades into repos, agents, roles and sessions,
so removing an account would take its work with it; an account is disabled
instead, which ends its sessions and its tokens (auth.user_for_session and
auth.agent_for_token both check) and leaves everything it built attributable.
"""
from __future__ import annotations

import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import config
from ..auth import Actor, audit, hash_password, require_admin
from ..db import get_db, now
from .auth import _user_json

router = APIRouter(prefix="/api/users", tags=["users"])

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,38}$")

ACCENTS = ("violet", "cyan", "green", "amber", "red", "pink", "blue", "plain")


class CreateUserBody(BaseModel):
    username: str = Field(min_length=1, max_length=39)
    password: str = Field(min_length=8, max_length=256)
    display_name: str = Field(default="", max_length=80)
    email: str = Field(default="", max_length=200)
    is_admin: bool = False

    @field_validator("username")
    @classmethod
    def _shape(cls, v: str) -> str:
        # Usernames are path segments (/{owner}/{name}) and directory names in
        # the repo store, so the alphabet is the one both are happy with.
        if not USERNAME_RE.match(v):
            raise ValueError("lowercase letters, digits, . _ - only; must start alphanumeric")
        return v


class UpdateUserBody(BaseModel):
    display_name: str | None = Field(default=None, max_length=80)
    email: str | None = Field(default=None, max_length=200)
    accent: str | None = None
    is_admin: bool | None = None


class ResetPasswordBody(BaseModel):
    password: str = Field(min_length=8, max_length=256)


def _load(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such user")
    return row


def _not_in_system_auth(what: str) -> None:
    if config.system_auth():
        raise HTTPException(status_code=400, detail=(
            f"{what} belongs to the server under GATEKEEP_AUTH=system — "
            "manage it with the server's own account tools"))


def _other_admins(conn: sqlite3.Connection, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM users WHERE is_admin = 1 AND disabled = 0 AND id != ?",
        (user_id,)).fetchone()[0]


@router.get("")
def list_users(actor: Actor = Depends(require_admin),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    rows = conn.execute("SELECT * FROM users ORDER BY created_at, id").fetchall()
    return {"users": [_user_json(r) for r in rows]}


@router.post("", status_code=201)
def create_user(body: CreateUserBody, actor: Actor = Depends(require_admin),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    _not_in_system_auth("creating an account")
    if body.password == config.DEFAULT_PASSWORD:
        raise HTTPException(status_code=400, detail="that is the shipped default password")
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (body.username,)).fetchone():
        raise HTTPException(status_code=409, detail="that username is taken")
    cur = conn.execute(
        """INSERT INTO users (username, email, display_name, password_hash, accent,
                              is_admin, must_change_password, created_at)
           VALUES (?,?,?,?,?,?,1,?)""",
        (body.username, body.email, body.display_name or body.username,
         hash_password(body.password), "violet", int(body.is_admin), now()))
    audit(conn, actor, "user.create",
          detail=f"{body.username}{' (admin)' if body.is_admin else ''}")
    return _user_json(_load(conn, cur.lastrowid))


@router.get("/{user_id}")
def get_user(user_id: int, actor: Actor = Depends(require_admin),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return _user_json(_load(conn, user_id))


@router.patch("/{user_id}")
def update_user(user_id: int, body: UpdateUserBody,
                actor: Actor = Depends(require_admin),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, user_id)
    if body.is_admin is not None and body.is_admin != bool(row["is_admin"]):
        _not_in_system_auth("who is an admin")
    if body.accent is not None and body.accent not in ACCENTS:
        raise HTTPException(status_code=400, detail="unknown accent")
    if body.is_admin is False and row["is_admin"] and not _other_admins(conn, user_id):
        raise HTTPException(status_code=400, detail="that is the last admin")
    fields, values, changed = [], [], []
    for key in ("display_name", "email", "accent", "is_admin"):
        val = getattr(body, key)
        if val is None:
            continue
        fields.append(f"{key} = ?")
        values.append(int(val) if key == "is_admin" else val)
        changed.append(key)
    if fields:
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?",
                     (*values, user_id))
        audit(conn, actor, "user.update",
              detail=f"{row['username']}: {', '.join(changed)}")
    return _user_json(_load(conn, user_id))


@router.post("/{user_id}/password")
def reset_password(user_id: int, body: ResetPasswordBody,
                   actor: Actor = Depends(require_admin),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, user_id)
    _not_in_system_auth("a password")
    if body.password == config.DEFAULT_PASSWORD:
        raise HTTPException(status_code=400, detail="that is the shipped default password")
    # An admin reset is a handover, so the account is asked to pick its own
    # next; a self-service change through /api/password clears the flag.
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = ? WHERE id = ?",
        (hash_password(body.password), int(user_id != actor.user_id), user_id))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    audit(conn, actor, "user.password_set", detail=f"{row['username']}: by an admin")
    return _user_json(_load(conn, user_id))


@router.post("/{user_id}/disable")
def disable_user(user_id: int, actor: Actor = Depends(require_admin),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, user_id)
    if user_id == actor.user_id:
        raise HTTPException(status_code=400, detail="you cannot disable yourself")
    if row["is_admin"] and not _other_admins(conn, user_id):
        raise HTTPException(status_code=400, detail="that is the last admin")
    conn.execute("UPDATE users SET disabled = 1 WHERE id = ?", (user_id,))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    audit(conn, actor, "user.disable", detail=row["username"])
    return _user_json(_load(conn, user_id))


@router.post("/{user_id}/enable")
def enable_user(user_id: int, actor: Actor = Depends(require_admin),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, user_id)
    conn.execute("UPDATE users SET disabled = 0 WHERE id = ?", (user_id,))
    audit(conn, actor, "user.enable", detail=row["username"])
    return _user_json(_load(conn, user_id))
