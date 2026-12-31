"""The account PIN: a second factor for what a session alone should not do.

A signed-in browser is a cookie on a machine. Approving a run spends money,
minting a token hands out authority, deleting a repository is destructive and
the worker switch starts every queued run on the box — so each asks for the
PIN as well, and the phone's Approve asks for the same one. It is one secret,
one count of wrong guesses and one lock, wherever the guess came from; a lock
is opened only by proving the account password, which is the thing the PIN
stands in for.

The PIN is never a scope: nothing an agent token holds can set, check or clear
one. Setting it the first time needs only the session. Every change after that
needs the current PIN or the password, because a page left open must not be
enough to swap the factor for one the finder knows.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import Depends, Header, HTTPException

from . import config, hostaccount
from .auth import Actor, audit, hash_password, require_human, verify_password
from .db import get_db, now

PIN_HEADER = "X-Gatekeep-Pin"


class PinError(Exception):
    """A request that cannot be honoured: wrong shape, missing proof."""


class WrongProof(PinError):
    """The proof offered — current PIN or password — did not check out."""


class Throttled(PinError):
    """Too many wrong passwords recently; the login form's own limit."""


class Unset(Exception):
    pass


class Locked(Exception):
    pass


class Wrong(Exception):
    def __init__(self, failures_left: int) -> None:
        super().__init__("wrong PIN")
        self.failures_left = failures_left


# --------------------------------------------------------------------------- #
# state
# --------------------------------------------------------------------------- #

def row(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM user_pin WHERE user_id=?", (user_id,)).fetchone()


def status(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """What a page may know: whether one is set, whether it is locked, and how
    many guesses are left. Never the hash."""
    limit = config.PIN_MAX_FAILURES
    r = row(conn, user_id)
    if r is None or not r["pin_hash"]:
        return {"set": False, "locked": False, "failures_left": limit, "max": limit}
    return {"set": True, "locked": bool(r["locked"]),
            "failures_left": max(0, limit - r["failures"]), "max": limit}


def is_usable(conn: sqlite3.Connection, user_id: int) -> bool:
    """Set and not locked: the phone offers Approve exactly when this holds."""
    st = status(conn, user_id)
    return st["set"] and not st["locked"]


def _valid(pin: str) -> bool:
    return pin.isdigit() and 4 <= len(pin) <= 8


# --------------------------------------------------------------------------- #
# checking
# --------------------------------------------------------------------------- #

def check(conn: sqlite3.Connection, actor: Actor, pin: str, via: str = "web") -> None:
    """One guess. Raises Unset, Locked, or Wrong; returns quietly on a match.

    The count is committed before Wrong is raised. The web's connection rolls
    back on any exception (db.get_db), which would otherwise undo the very
    thing a wrong guess must leave behind — and a lock that never arrives is
    the one failure mode this module exists to prevent.
    """
    r = row(conn, actor.user_id)
    if r is None or not r["pin_hash"]:
        raise Unset()
    if r["locked"]:
        raise Locked()
    if verify_password(pin, r["pin_hash"]):
        # Checking a guess is slow on purpose, so the lock may have come down
        # while this one was being checked.
        if row(conn, actor.user_id)["locked"]:
            raise Locked()
        if r["failures"]:
            conn.execute("UPDATE user_pin SET failures=0, updated_at=? WHERE user_id=?",
                         (now(), actor.user_id))
        return
    # Counted in the UPDATE, not from the row read above: guesses sent at once
    # would all have read the same count.
    conn.execute(
        "UPDATE user_pin SET failures=failures+1, locked=(failures+1 >= ?), updated_at=? "
        "WHERE user_id=?", (config.PIN_MAX_FAILURES, now(), actor.user_id))
    failures = row(conn, actor.user_id)["failures"]
    locked = failures >= config.PIN_MAX_FAILURES
    if locked:
        from . import notify
        notify.retire_approvals(conn, actor.user_id)
        audit(conn, actor, "pin.locked", detail=via)
    conn.commit()
    if locked:
        raise Locked()
    raise Wrong(config.PIN_MAX_FAILURES - failures)


def verify_account_password(conn: sqlite3.Connection, user_id: int, password: str) -> bool:
    """The password behind this login — the server account's under system auth,
    gatekeep's own otherwise. Counted and throttled like the login form, because
    a PIN reset is a second place to guess it."""
    user = conn.execute("SELECT username, os_user, password_hash FROM users WHERE id=?",
                        (user_id,)).fetchone()
    if user is None:
        return False
    name = user["os_user"] or user["username"]
    if hostaccount.throttled(name):
        raise Throttled("too many failed attempts — wait a few minutes")
    if config.system_auth():
        account = hostaccount.lookup(user["os_user"] or "")
        return account is not None and hostaccount.verify(account, password)
    ok = verify_password(password, user["password_hash"])
    if not ok:
        hostaccount.record_failure(name)
    return ok


def _prove(conn: sqlite3.Connection, actor: Actor,
           current_pin: str | None, password: str | None) -> str:
    """Which proof let this change through, for the audit row. The first PIN
    needs none; after that the current PIN, or the password — which is also the
    only way out of a lock."""
    st = status(conn, actor.user_id)
    if not st["set"]:
        return "first"
    if password is not None:
        if not verify_account_password(conn, actor.user_id, password):
            raise WrongProof("wrong password")
        return "by password"
    if st["locked"]:
        raise WrongProof("the PIN is locked — prove your password instead")
    if current_pin is None:
        raise PinError("the current PIN or your password is needed")
    try:
        check(conn, actor, current_pin)
    except Wrong as exc:
        raise WrongProof(f"wrong PIN — {exc.failures_left} left") from None
    except Locked:
        raise WrongProof("the PIN is locked — prove your password instead") from None
    return "by pin"


# --------------------------------------------------------------------------- #
# setting and clearing
# --------------------------------------------------------------------------- #

def set_pin(conn: sqlite3.Connection, actor: Actor, pin: str, *,
            current_pin: str | None = None, password: str | None = None) -> None:
    """Setting a PIN also unlocks: the lock exists to make somebody come back
    with the password, and this is them coming back."""
    if not _valid(pin):
        raise PinError("a PIN is 4 to 8 digits")
    how = _prove(conn, actor, current_pin, password)
    conn.execute(
        """INSERT INTO user_pin (user_id, pin_hash, failures, locked, updated_at)
           VALUES (?,?,0,0,?)
           ON CONFLICT(user_id) DO UPDATE SET pin_hash=excluded.pin_hash, failures=0,
                                             locked=0, updated_at=excluded.updated_at""",
        (actor.user_id, hash_password(pin), now()))
    audit(conn, actor, "pin.set", detail=how)


def clear(conn: sqlite3.Connection, actor: Actor, *,
          current_pin: str | None = None, password: str | None = None) -> None:
    if not status(conn, actor.user_id)["set"]:
        raise PinError("no PIN is set")
    how = _prove(conn, actor, current_pin, password)
    conn.execute(
        "UPDATE user_pin SET pin_hash='', failures=0, locked=0, updated_at=? WHERE user_id=?",
        (now(), actor.user_id))
    from . import notify
    notify.retire_approvals(conn, actor.user_id)
    audit(conn, actor, "pin.clear", detail=how)


# --------------------------------------------------------------------------- #
# the step-up dependency
# --------------------------------------------------------------------------- #

def _problem(status_code: int, kind: str, message: str, **extra: Any) -> HTTPException:
    """The page reads `pin` to decide what to do: send you to set one, ask for
    it, show the guess count, or send you to reset it."""
    return HTTPException(status_code=status_code,
                         detail={"message": message, "pin": kind, **extra})


def demand(conn: sqlite3.Connection, actor: Actor, offered: str | None) -> None:
    """The step-up itself. Handlers call it *after* their own 404 and ownership
    checks, so a wrong repository or somebody else's run answers as it always
    did and the PIN is only ever asked for something the person may do."""
    st = status(conn, actor.user_id)
    if not st["set"]:
        raise _problem(428, "unset", "set a PIN first")
    if st["locked"]:
        raise _problem(423, "locked", "the PIN is locked — reset it with your password")
    if offered is None:
        raise _problem(428, "required", "this needs your PIN")
    try:
        check(conn, actor, offered)
    except Wrong as exc:
        raise _problem(403, "wrong", f"wrong PIN — {exc.failures_left} left",
                       failures_left=exc.failures_left)
    except Locked:
        raise _problem(423, "locked", "the PIN is locked — reset it with your password")


PinHeader = Header(default=None, alias=PIN_HEADER)


def require_pin(actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function"),
                offered: str | None = PinHeader) -> Actor:
    """A human, and their PIN in the request, for handlers with nothing of
    their own to check first. Built on require_human, never on a scope: an
    agent has no PIN and must never be offered a way to have one."""
    demand(conn, actor, offered)
    return actor
