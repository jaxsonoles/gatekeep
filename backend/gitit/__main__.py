from __future__ import annotations

import getpass
import os
import sys

import uvicorn

from . import config
from .auth import Actor, audit, hash_password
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
    print(f"[gitit] password updated for {username}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["passwd"]:
        if len(sys.argv) != 3:
            print("usage: python -m gitit passwd <username>", file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(set_password(sys.argv[2]))

    uvicorn.run("gitit.main:app", host=config.HOST, port=config.PORT,
                reload=bool(os.environ.get("GITIT_RELOAD")))
