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


@router.get("/inspect")
def get_inspect(fresh: bool = False, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The Server agent page: the account's plan and usage, connectors, plugins,
    settings and sessions, read as that account, plus what its runs have spent
    here. A read, and only ever of your own account."""
    account = _account(actor, conn)
    spend = _spend(conn, actor)
    if account is None:
        return {"auth": config.AUTH_MODE, "account": None, "can_act": False,
                "problem": "this gatekeep account is not linked to a server account",
                "inspected": None, "spend": spend}
    can_act = hostaccount.can_act_as(account)
    return {"auth": config.AUTH_MODE, "account": account.as_json(), "can_act": can_act,
            "problem": "" if can_act else hostaccount.not_permitted(account),
            "inspected": claudecode.inspect(account, fresh=fresh) if can_act else None,
            "spend": spend}


def _spend(conn: sqlite3.Connection, actor: Actor) -> dict:
    """What this person's agents and conversations have cost through gatekeep,
    as the CLI reported it. NULL costs stay out of the sums, not rounded to 0."""
    def window(days: int | None) -> dict:
        since = (("AND r.created_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)", (f"-{days} days",))
                 if days else ("", ()))
        run = conn.execute(f"""
            SELECT COUNT(*) AS runs, COALESCE(SUM(r.cost_usd), 0) AS cost,
                   COALESCE(SUM(r.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(r.output_tokens), 0) AS output_tokens,
                   SUM(CASE WHEN r.status = 'succeeded' THEN 1 ELSE 0 END) AS succeeded,
                   SUM(CASE WHEN r.status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM agent_runs r JOIN agents a ON a.id = r.agent_id
            WHERE a.owner_id = ? {since[0]}""", (actor.user_id, *since[1])).fetchone()
        convo = conn.execute(f"""
            SELECT COUNT(*) AS conversations, COALESCE(SUM(r.cost_usd), 0) AS cost
            FROM conversations r WHERE r.created_by = ? {since[0]}""",
            (actor.user_id, *since[1])).fetchone()
        return {"runs": run["runs"], "run_cost": run["cost"],
                "input_tokens": run["input_tokens"], "output_tokens": run["output_tokens"],
                "succeeded": run["succeeded"] or 0, "failed": run["failed"] or 0,
                "conversations": convo["conversations"], "conversation_cost": convo["cost"]}
    return {"day": window(1), "week": window(7), "month": window(30),
            "all": window(None)}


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
