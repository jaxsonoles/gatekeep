"""What the permission relay talks to. No session, no token scope: the run's
own relay token, minted when it started and gone when it ends.

The token lets a run ask and read the answer to its own question. It cannot
answer — that is `POST /api/runs/{id}/prompts/{pid}/allow|deny`, a person's —
and it cannot reach any other run. Everything a run says here is data: the
tool name and its input are stored as text and shown as text.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

from .. import autoapprove, config, notify, prompts
from ..db import cursor, get_db

router = APIRouter(prefix="/api/relay", tags=["relay"])


class AskBody(BaseModel):
    tool_name: str = Field(min_length=1, max_length=80)
    input: dict[str, Any] = Field(default_factory=dict)


def _run_for(conn: sqlite3.Connection, run_id: int, offered: str | None) -> sqlite3.Row:
    run = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
    # One answer for a missing run, a finished one and a wrong token: the
    # relay is not owed a reason, and a reason would say which it was.
    if (run is None or not run["relay_token"] or not offered
            or not secrets.compare_digest(run["relay_token"], offered)):
        raise HTTPException(status_code=404, detail="not found")
    if run["status"] != "running":
        raise HTTPException(status_code=409, detail="the run is not running")
    return run


@router.post("/{run_id}/prompts", status_code=201)
def ask(run_id: int, body: AskBody,
        offered: str | None = Header(default=None, alias="X-Gatekeep-Relay"),
        conn: sqlite3.Connection = Depends(get_db, scope="function")):
    if not config.PROMPT_RELAY:
        raise HTTPException(status_code=404, detail="not found")
    run = _run_for(conn, run_id, offered)
    repo = conn.execute("SELECT auto_approve, auto_mode FROM repos WHERE id=?",
                        (run["repo_id"],)).fetchone()
    if repo and repo["auto_mode"]:
        # The blanket setting: every call is settled, not just the safe ones.
        # Same shape as the branch below — no ceiling check, no notification.
        row = prompts.auto_allow(conn, run, body.tool_name, body.input, reason="auto_mode")
        return {"id": row["id"]}
    if (repo and repo["auto_approve"]
            and autoapprove.classify(body.tool_name, body.input) == "allow"):
        # Settled on arrival: no ceiling check, no notification — a person
        # was never going to be asked.
        row = prompts.auto_allow(conn, run, body.tool_name, body.input)
        return {"id": row["id"]}
    open_count = len(prompts.pending(conn, run_id))
    if open_count >= 3:
        # A run asks one thing at a time; three open questions is a loop.
        raise HTTPException(status_code=429, detail="too many open prompts")
    row = prompts.open_prompt(conn, run_id, body.tool_name, body.input)
    notify.emit(conn, "prompt", run_id, note=f"wants to use {body.tool_name}",
                prompt_id=row["id"])
    return {"id": row["id"]}


@router.get("/{run_id}/prompts/{prompt_id}")
def poll(run_id: int, prompt_id: int,
         offered: str | None = Header(default=None, alias="X-Gatekeep-Relay"),
         wait: int = Query(default=0, ge=0, le=25),
         conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The answer, or {"decision": ""} after `wait` seconds without one. The
    request's connection is released before the wait so the poll holds no
    lock; each look is its own short read."""
    _run_for(conn, run_id, offered)
    try:
        row = prompts.load(conn, run_id, prompt_id)
    except prompts.PromptNotFound:
        raise HTTPException(status_code=404, detail="not found")
    conn.commit()
    deadline = time.time() + wait
    while not row["decision"] and time.time() < deadline:
        time.sleep(0.5)
        with cursor() as fresh:
            run = fresh.execute("SELECT status FROM agent_runs WHERE id=?",
                                (run_id,)).fetchone()
            row = fresh.execute("SELECT * FROM run_prompts WHERE id=?",
                                (prompt_id,)).fetchone()
        if run is None or run["status"] != "running":
            break
    return {"decision": row["decision"], "message": row["message"]}


@router.post("/{run_id}/prompts/{prompt_id}/expire")
def expire(run_id: int, prompt_id: int,
           offered: str | None = Header(default=None, alias="X-Gatekeep-Relay"),
           conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The relay gave up waiting. Closes the question as denied so the page
    stops showing a button that no longer does anything."""
    _run_for(conn, run_id, offered)
    return {"closed": prompts.expire(conn, run_id, prompt_id)}
