"""Your Claude Code: whether it is ready, and installing or signing in to it.

Always the signed-in person's own account and never anyone else's, so there is
no id in any of these paths to change. Installing and signing in are human-only
(rule 1): one fetches and runs an installer, the other decides whose
subscription every run of that account spends.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import claudecode, config, hostaccount
from ..auth import Actor, audit, require_human
from ..db import get_db
from ..hostaccount import HostAccount

router = APIRouter(prefix="/api/claude", tags=["claude"])


class CodeBody(BaseModel):
    code: str = Field(min_length=8, max_length=1024)


def _account(actor: Actor, conn: sqlite3.Connection) -> HostAccount | None:
    if not config.system_auth():
        # Password mode has one Claude Code, the one gatekeep itself runs with.
        return hostaccount.process_account()
    row = conn.execute("SELECT os_user FROM users WHERE id = ?",
                       (actor.user_id,)).fetchone()
    return hostaccount.lookup(row["os_user"]) if row and row["os_user"] else None


def _changeable(actor: Actor, conn: sqlite3.Connection) -> HostAccount:
    if not config.system_auth():
        # Every account shares gatekeep's own login in password mode, so letting
        # one of them sign it in would let them choose whose subscription the
        # others' runs spend.
        raise HTTPException(status_code=400, detail=(
            "installing or signing in to Claude Code from gatekeep needs GATEKEEP_AUTH=system"))
    account = _account(actor, conn)
    if account is None:
        raise HTTPException(status_code=400,
                            detail="this gatekeep account is not linked to a server account")
    if not hostaccount.can_act_as(account):
        raise HTTPException(status_code=403, detail=hostaccount.not_permitted(account))
    return account


def _jobs(account: HostAccount) -> dict:
    return {kind: (found.as_json() if (found := claudecode.job(account, kind)) else None)
            for kind in ("install", "login")}


@router.get("")
def get_status(fresh: bool = False, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    account = _account(actor, conn)
    if account is None:
        return {"auth": config.AUTH_MODE, "account": None, "can_act": False,
                "status": None, "jobs": {"install": None, "login": None},
                "problem": "this gatekeep account is not linked to a server account"}
    can_act = hostaccount.can_act_as(account)
    return {"auth": config.AUTH_MODE, "account": account.as_json(), "can_act": can_act,
            "status": claudecode.status(account, fresh=fresh) if can_act else None,
            "jobs": _jobs(account),
            "problem": "" if can_act else hostaccount.not_permitted(account),
            "install_command": f"curl -fsSL {config.CLAUDE_INSTALL_URL} | bash"}


@router.post("/install")
def install(actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db, scope="function")):
    account = _changeable(actor, conn)
    started = claudecode.start_install(account)
    audit(conn, actor, "claude.install", detail=f"as {account.name}")
    return started.as_json()


@router.post("/login")
def login(actor: Actor = Depends(require_human),
          conn: sqlite3.Connection = Depends(get_db, scope="function")):
    account = _changeable(actor, conn)
    started = claudecode.start_login(account)
    audit(conn, actor, "claude.login_start", detail=f"as {account.name}")
    return started.as_json()


@router.post("/login/code")
def login_code(body: CodeBody, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    account = _changeable(actor, conn)
    code = body.code.strip()
    if not claudecode.CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="that does not look like a sign-in code")
    found = claudecode.submit_code(account, code)
    if found is None:
        raise HTTPException(status_code=409, detail="start signing in first")
    audit(conn, actor, "claude.login",
          detail=f"as {account.name}: {found.state}")
    return {**found.as_json(), "status": claudecode.status(account, fresh=True)}


@router.post("/{kind}/cancel")
def cancel(kind: str, actor: Actor = Depends(require_human),
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    if kind not in ("install", "login"):
        raise HTTPException(status_code=404, detail="no such job")
    account = _changeable(actor, conn)
    found = claudecode.cancel(account, kind)
    audit(conn, actor, f"claude.{kind}_cancel", detail=f"as {account.name}")
    return found.as_json() if found else {"state": "idle"}
