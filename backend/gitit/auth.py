"""Sessions for humans, scoped tokens for agents.

An *actor* is whoever is making the request. Both kinds flow through the same
struct so every write path can record who did it without special-casing.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Cookie, Depends, Header, HTTPException, Request

from . import config
from .db import get_db, now

SESSION_COOKIE = "gitit_session"
TOKEN_PREFIX = "gitit"

# Opening a pull is its own capability, not a side effect of being able to push.
# An agent that may write a branch is not thereby an agent that may put work in
# front of a human as ready (rule 3).
ALL_SCOPES = ("repo:read", "repo:write", "issues:write", "runs:write",
              "board:write", "pulls:write")


# --------------------------------------------------------------------------- #
# passwords
# --------------------------------------------------------------------------- #

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1,
                            dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #

def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ",
        time.gmtime(time.time() + config.SESSION_TTL_DAYS * 86400),
    )
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (token, user_id, now(), expires),
    )
    return token


def destroy_session(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def user_for_session(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    row = conn.execute(
        """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token = ? AND s.expires_at > ? AND u.disabled = 0""",

        (token, now()),
    ).fetchone()
    return row


# --------------------------------------------------------------------------- #
# agent tokens
# --------------------------------------------------------------------------- #

def mint_token() -> tuple[str, str, str]:
    """Returns (full_token, prefix, sha256_hash). The full token is shown once."""
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(24)
    full = f"{TOKEN_PREFIX}_{prefix}_{secret}"
    return full, prefix, hashlib.sha256(full.encode()).hexdigest()


def agent_for_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not token.startswith(f"{TOKEN_PREFIX}_"):
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = conn.execute(
        """SELECT t.id AS token_id, t.scopes, t.repo_id, t.agent_id,
                  a.name AS agent_name, a.owner_id
           FROM agent_tokens t JOIN agents a ON a.id = t.agent_id
                               JOIN users u ON u.id = a.owner_id
           WHERE t.token_hash = ? AND t.revoked = 0 AND u.disabled = 0""",

        (digest,),
    ).fetchone()
    if row:
        conn.execute("UPDATE agent_tokens SET last_used_at = ? WHERE id = ?",
                     (now(), row["token_id"]))
    return row


# --------------------------------------------------------------------------- #
# actor resolution
# --------------------------------------------------------------------------- #

@dataclass
class Actor:
    kind: str                 # 'user' | 'agent'
    id: int
    name: str
    user_id: int              # owning user in both cases
    scopes: tuple[str, ...] = ALL_SCOPES
    repo_id: int | None = None   # agent tokens may be pinned to one repo

    def can(self, scope: str) -> bool:
        return scope in self.scopes

    def may_touch_repo(self, repo_id: int) -> bool:
        return self.repo_id is None or self.repo_id == repo_id

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "name": self.name,
                "scopes": list(self.scopes), "repo_id": self.repo_id}


def _actor_from_request(request: Request, conn: sqlite3.Connection) -> Actor | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        row = agent_for_token(conn, header[7:].strip())
        if row:
            return Actor(kind="agent", id=row["agent_id"], name=row["agent_name"],
                         user_id=row["owner_id"],
                         scopes=tuple(s.strip() for s in row["scopes"].split(",") if s.strip()),
                         repo_id=row["repo_id"])
        return None
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        user = user_for_session(conn, token)
        if user:
            return Actor(kind="user", id=user["id"], name=user["username"],
                         user_id=user["id"])
    return None


def anonymous_ok_actor(request: Request,
                       conn: sqlite3.Connection = Depends(get_db)) -> Actor | None:
    """Resolve without gating. Only for /api/me, which has to be able to tell a
    logged-out browser that it is logged out."""
    return _actor_from_request(request, conn)


def optional_actor(request: Request,
                   conn: sqlite3.Connection = Depends(get_db)) -> Actor | None:
    """The dependency on every read that a stranger might otherwise get. With
    REQUIRE_LOGIN this is the one place anonymous is refused, so a future
    endpoint that depends on it is covered without remembering to."""
    actor = _actor_from_request(request, conn)
    if actor is None and config.REQUIRE_LOGIN:
        raise HTTPException(status_code=401, detail="authentication required")
    return actor



def current_actor(request: Request,
                  conn: sqlite3.Connection = Depends(get_db)) -> Actor:
    actor = _actor_from_request(request, conn)
    if actor is None:
        raise HTTPException(status_code=401, detail="authentication required")
    return actor


def require_human(actor: Actor = Depends(current_actor)) -> Actor:
    """Guards the controls an agent must never be able to work by itself:
    approving its own run, minting tokens, deleting repos."""
    if actor.kind != "user":
        raise HTTPException(status_code=403,
                            detail="this action requires a signed-in user")
    return actor


def require_admin(actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db)) -> Actor:
    """Account management. Built on require_human rather than on a scope on
    purpose: creating a login is authority of the same class as minting a token
    (rule 1), and ALL_SCOPES is the vocabulary of what an agent may do, which
    this must never be."""
    row = conn.execute("SELECT is_admin FROM users WHERE id = ?",
                       (actor.user_id,)).fetchone()
    if row is None or not row["is_admin"]:
        raise HTTPException(status_code=403, detail="this action requires an admin")
    return actor


def require_scope(scope: str):

    def dep(actor: Actor = Depends(current_actor)) -> Actor:
        if actor.kind == "agent" and not actor.can(scope):
            raise HTTPException(status_code=403,
                                detail=f"token is missing the '{scope}' scope")
        return actor
    return dep


def audit(conn: sqlite3.Connection, actor: Actor | None, action: str,
          repo_id: int | None = None, detail: str = "") -> None:
    conn.execute(
        """INSERT INTO audit_log (ts, actor_kind, actor_id, actor_name, owner_id,
                                  repo_id, action, detail)
           VALUES (?,?,?,?,?,?,?,?)""",
        (now(), actor.kind if actor else "anonymous", actor.id if actor else None,
         actor.name if actor else "", actor.user_id if actor else None,
         repo_id, action, detail),
    )
