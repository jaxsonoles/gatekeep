from __future__ import annotations

import getpass
import os
import sys

import uvicorn

from . import config, hostaccount
from .auth import Actor, LinkConflict, audit, hash_password, link_account
from .db import cursor, init_db


def set_password(username: str) -> int:
    """Deliberately a shell command and not an endpoint: recovering from a weak
    password should need access to the box, not a session on the thing that is
    already exposed."""
    config.ensure_dirs()
    init_db()
    with cursor() as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?",
                           (username,)).fetchone()
    if row is None:
        print(f"no such user: {username}", file=sys.stderr)
        return 1

    password = getpass.getpass(f"new password for {username}: ")
    if password != getpass.getpass("repeat: "):
        print("passwords did not match", file=sys.stderr)
        return 1
    if len(password) < 8:
        print("too short — use at least 8 characters", file=sys.stderr)
        return 1
    if password == config.DEFAULT_PASSWORD:
        print("that is the default password", file=sys.stderr)
        return 1

    with cursor() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                     (hash_password(password), row["id"]))
        actor = Actor("user", row["id"], username, row["id"])
        audit(conn, actor, "user.password_set", detail="via cli")
    print(f"[gatekeep] password updated for {username}")
    if config.system_auth():
        print("[gatekeep] note: GATEKEEP_AUTH=system is on, so this password is not used "
              "to sign in — the server account's is")
    return 0


def link(username: str, os_user: str) -> int:
    """Link a gatekeep account to a server account. A shell command for the same
    reason `passwd` is: it decides who an account is, and that should need the
    box, not a session on the thing being decided about."""
    config.ensure_dirs()
    init_db()
    account = hostaccount.lookup(os_user)
    if account is None:
        print(f"no such server account: {os_user}", file=sys.stderr)
        return 1
    reason = hostaccount.refusal(account)
    if reason:
        print(f"{os_user} cannot sign in to gatekeep: {reason}", file=sys.stderr)
        return 1
    with cursor() as conn:
        row = conn.execute("SELECT id, os_user FROM users WHERE username = ?",
                           (username,)).fetchone()
        if row is None:
            print(f"no such gatekeep account: {username}", file=sys.stderr)
            return 1
        try:
            link_account(conn, row["id"], os_user,
                         Actor("user", row["id"], username, row["id"]), "via cli")
        except LinkConflict as exc:
            print(str(exc), file=sys.stderr)
            return 1
    print(f"[gatekeep] '{username}' now signs in as the server account '{os_user}'")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["passwd"]:
        if len(sys.argv) != 3:
            print("usage: python -m gatekeep passwd <username>", file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(set_password(sys.argv[2]))
    if sys.argv[1:2] == ["link"]:
        if len(sys.argv) != 4:
            print("usage: python -m gatekeep link <gatekeep-username> <server-account>",
                  file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(link(sys.argv[2], sys.argv[3]))

    uvicorn.run("gatekeep.main:app", host=config.HOST, port=config.PORT,
                reload=bool(os.environ.get("GATEKEEP_RELOAD")))
