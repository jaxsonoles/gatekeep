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

from . import config, hostaccount
from .db import get_db, now
from .hostaccount import HostAccount

SESSION_COOKIE = "gatekeep_session"
TOKEN_PREFIX = "gatekeep"
# Tokens minted under the old name keep working. The prefix is only a quick
# reject; the hash covers the whole string, so an old token still matches
# nothing but its own row.
LEGACY_TOKEN_PREFIXES = ("gitit",)

# Opening a pull is its own capability, not a side effect of being able to push.
# An agent that may write a branch is not thereby an agent that may put work in
# front of a human as ready (rule 3). Merging one is named on its own again:
# it moves the default branch, and a token that may open a pull is not
# thereby one that may land it (rule 33).
ALL_SCOPES = ("repo:read", "repo:write", "issues:write", "runs:write",
              "board:write", "pulls:write", "pulls:merge")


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
    # Under system auth an unlinked account has no way to have signed in, so a
    # session it holds is one left over from password mode and is not honoured.
    linked = " AND u.os_user IS NOT NULL" if config.system_auth() else ""
    row = conn.execute(
        f"""SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token = ? AND s.expires_at > ? AND u.disabled = 0{linked}""",
        (token, now()),
    ).fetchone()
    return row


# --------------------------------------------------------------------------- #
# server accounts
# --------------------------------------------------------------------------- #

# A password hash that no password verifies. What a gatekeep account created by a
# server sign-in stores, so switching back to password mode cannot open it.
NO_PASSWORD = "!"


class LinkConflict(Exception):
    pass


def user_for_account(conn: sqlite3.Connection, account: HostAccount) -> sqlite3.Row:
    """The gatekeep account a server account signs in as, made on first sign-in.

    A gatekeep account that merely shares the name is never taken over: it may have
    been made in password mode for somebody else entirely. Linking one is
    `python -m gatekeep link`, a shell command, for the same reason `passwd` is.
    """
    row = conn.execute("SELECT * FROM users WHERE os_user = ?",
                       (account.name,)).fetchone()
    if row is None:
        if conn.execute("SELECT 1 FROM users WHERE username = ?",
                        (account.name,)).fetchone():
            raise LinkConflict(
                f"a gatekeep account named '{account.name}' already exists and is not "
                f"linked to this server account. On the server, run: "
                f"python -m gatekeep link {account.name} {account.name}")
        cur = conn.execute(
            """INSERT INTO users (username, email, display_name, password_hash,
                                  accent, is_admin, os_user, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (account.name, "", _gecos_name(account), NO_PASSWORD, "violet",
             int(hostaccount.is_admin(account)), account.name, now()))
        row = conn.execute("SELECT * FROM users WHERE id = ?",
                           (cur.lastrowid,)).fetchone()
        audit(conn, Actor("user", row["id"], row["username"], row["id"]),
              "user.create", detail=f"{account.name} (server account)")
        return row
    admin = int(hostaccount.is_admin(account))
    if admin != row["is_admin"]:
        conn.execute("UPDATE users SET is_admin = ? WHERE id = ?", (admin, row["id"]))
        audit(conn, Actor("user", row["id"], row["username"], row["id"]),
              "user.update", detail=f"{row['username']}: is_admin from server groups")
        row = conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
    return row


def link_account(conn: sqlite3.Connection, user_id: int, os_user: str,
                 actor: Actor | None, how: str) -> None:
    """Point a gatekeep account at a server account, ending its existing sessions:
    they were opened with a password that no longer decides who this is."""
    taken = conn.execute("SELECT username FROM users WHERE os_user = ? AND id != ?",
                         (os_user, user_id)).fetchone()
    if taken:
        raise LinkConflict(f"{os_user} is already linked to '{taken['username']}'")
    conn.execute("UPDATE users SET os_user = ?, must_change_password = 0 WHERE id = ?",
                 (os_user, user_id))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    audit(conn, actor, "user.link", detail=f"to server account {os_user} ({how})")


def _gecos_name(account: HostAccount) -> str:
    import pwd
    try:
        full = pwd.getpwnam(account.name).pw_gecos.split(",")[0].strip()
    except KeyError:
        full = ""
    return full or account.name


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
    if not token.startswith(tuple(f"{p}_" for p in (TOKEN_PREFIX, *LEGACY_TOKEN_PREFIXES))):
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
                       conn: sqlite3.Connection = Depends(get_db, scope="function")) -> Actor | None:
    """Resolve without gating. Only for /api/me, which has to be able to tell a
    logged-out browser that it is logged out."""
    return _actor_from_request(request, conn)


def optional_actor(request: Request,
                   conn: sqlite3.Connection = Depends(get_db, scope="function")) -> Actor | None:
    """The dependency on every read that a stranger might otherwise get. With
    REQUIRE_LOGIN this is the one place anonymous is refused, so a future
    endpoint that depends on it is covered without remembering to."""
    actor = _actor_from_request(request, conn)
    if actor is None and config.REQUIRE_LOGIN:
        raise HTTPException(status_code=401, detail="authentication required")
    return actor



def current_actor(request: Request,
                  conn: sqlite3.Connection = Depends(get_db, scope="function")) -> Actor:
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
                  conn: sqlite3.Connection = Depends(get_db, scope="function")) -> Actor:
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
