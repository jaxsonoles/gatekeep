"""Agents, their scoped tokens, and their runs.

The idea that separates gitit from a plain forge: an agent is a first-class
account with its own narrow credentials, every run it does is a reviewable
record, and the repo owner holds an approval gate in front of the work.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from ..auth import (ALL_SCOPES, Actor, audit, current_actor, mint_token,
                    require_human)
from ..db import get_db, now

router = APIRouter(prefix="/api", tags=["agents"])

RUN_STATES = ("awaiting_approval", "queued", "running", "succeeded", "failed",
              "denied", "cancelled")
TERMINAL = ("succeeded", "failed", "denied", "cancelled")


class AgentBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    provider: str = Field(default="claude-code", max_length=64)
    model: str = Field(default="", max_length=96)
    role_id: int | None = None


class AgentPatch(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=96)
    status: str | None = None
    role_id: int | None = None


class TokenBody(BaseModel):
    name: str = Field(default="", max_length=64)
    scopes: list[str] = Field(default_factory=lambda: ["repo:read"])
    repo_id: int | None = None

    @field_validator("scopes")
    @classmethod
    def _known(cls, v: list[str]) -> list[str]:
        bad = [s for s in v if s not in ALL_SCOPES]
        if bad:
            raise ValueError(f"unknown scopes: {', '.join(bad)}")
        return v or ["repo:read"]


class RunBody(BaseModel):
    agent_id: int
    repo_id: int | None = None
    task: str = Field(min_length=1, max_length=4000)
    branch: str = Field(default="", max_length=200)


class RunStatusBody(BaseModel):
    status: str
    summary: str = Field(default="", max_length=4000)

    @field_validator("status")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in RUN_STATES:
            raise ValueError(f"status must be one of {', '.join(RUN_STATES)}")
        return v


class EventBody(BaseModel):
    kind: str = Field(default="log", max_length=32)
    message: str = Field(min_length=1, max_length=8000)


def _own_agent(conn: sqlite3.Connection, actor: Actor, agent_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM agents WHERE id=? AND owner_id=?",
                       (agent_id, actor.user_id)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return row


# --------------------------------------------------------------------------- #
# agents
# --------------------------------------------------------------------------- #

@router.get("/agents")
def list_agents(actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db)):
    rows = conn.execute(
        """SELECT a.*,
                  (SELECT COUNT(*) FROM agent_runs r WHERE r.agent_id = a.id) AS runs,
                  (SELECT COUNT(*) FROM agent_runs r
                     WHERE r.agent_id = a.id AND r.status = 'awaiting_approval')
                     AS pending,
                  (SELECT COUNT(*) FROM agent_tokens t
                     WHERE t.agent_id = a.id AND t.revoked = 0) AS tokens,
                  -- NULL when nothing has ever reported a cost, which reads
                  -- differently in the UI from a genuine zero.
                  (SELECT SUM(r.cost_usd) FROM agent_runs r
                     WHERE r.agent_id = a.id) AS spend,
                  ro.slug AS role_slug, ro.name AS role_name,
                  ro.write_scope AS role_write_scope
           FROM agents a LEFT JOIN agent_roles ro ON ro.id = a.role_id
           WHERE a.owner_id = ? ORDER BY a.name""",
        (actor.user_id,)).fetchall()
    return {"agents": [dict(r) for r in rows]}


def _own_role(conn: sqlite3.Connection, actor: Actor, role_id: int | None) -> int | None:
    """A role only attaches to an agent of the same owner. A missing one 404s
    rather than silently detaching, so a typo is visible."""
    if not role_id:
        return None
    row = conn.execute("SELECT owner_id FROM agent_roles WHERE id=?",
                       (role_id,)).fetchone()
    if row is None or row["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="role not found")
    return role_id


@router.post("/agents", status_code=201)
def create_agent(body: AgentBody, actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db)):
    dup = conn.execute("SELECT 1 FROM agents WHERE owner_id=? AND name=?",
                       (actor.user_id, body.name)).fetchone()
    if dup:
        raise HTTPException(status_code=409, detail="you already have an agent by that name")
    role_id = _own_role(conn, actor, body.role_id)
    cur = conn.execute(
        """INSERT INTO agents (owner_id, name, description, provider, model,
                               role_id, status, created_at)
           VALUES (?,?,?,?,?,?, 'idle', ?)""",
        (actor.user_id, body.name, body.description, body.provider, body.model,
         role_id, now()),
    )
    audit(conn, actor, "agent.create", None, body.name)
    return dict(conn.execute("SELECT * FROM agents WHERE id=?",
                             (cur.lastrowid,)).fetchone())


@router.get("/agents/{agent_id}")
def get_agent(agent_id: int, actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db)):
    agent = _own_agent(conn, actor, agent_id)
    tokens = conn.execute(
        """SELECT t.id, t.name, t.prefix, t.scopes, t.repo_id, t.created_at,
                  t.last_used_at, t.revoked, r.name AS repo_name
           FROM agent_tokens t LEFT JOIN repos r ON r.id = t.repo_id
           WHERE t.agent_id = ? ORDER BY t.id DESC""", (agent_id,)).fetchall()
    runs = conn.execute(
        """SELECT r.*, rp.name AS repo_name FROM agent_runs r
           LEFT JOIN repos rp ON rp.id = r.repo_id
           WHERE r.agent_id = ? ORDER BY r.id DESC LIMIT 50""", (agent_id,)).fetchall()
    return {"agent": dict(agent), "tokens": [dict(t) for t in tokens],
            "runs": [dict(r) for r in runs]}


@router.patch("/agents/{agent_id}")
def patch_agent(agent_id: int, body: AgentPatch,
                actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db)):
    agent = _own_agent(conn, actor, agent_id)
    fields, values = [], []
    for key in ("description", "provider", "model", "status", "role_id"):
        val = getattr(body, key)
        if val is None:
            continue
        if key == "role_id":
            val = _own_role(conn, actor, val)
        fields.append(f"{key} = ?"); values.append(val)
    if fields:
        values.append(agent_id)
        conn.execute(f"UPDATE agents SET {', '.join(fields)} WHERE id=?", values)
        audit(conn, actor, "agent.update", None,
              f"{agent['name']}: {', '.join(f.split(' =')[0] for f in fields)}")
    return dict(conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone())


@router.delete("/agents/{agent_id}")
def delete_agent(agent_id: int, actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db)):
    agent = _own_agent(conn, actor, agent_id)
    conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
    audit(conn, actor, "agent.delete", None, agent["name"])
    return {"ok": True}


# --------------------------------------------------------------------------- #
# tokens — minted by a human, shown exactly once
# --------------------------------------------------------------------------- #

@router.post("/agents/{agent_id}/tokens", status_code=201)
def create_token(agent_id: int, body: TokenBody,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db)):
    agent = _own_agent(conn, actor, agent_id)
    if body.repo_id is not None:
        owns = conn.execute("SELECT 1 FROM repos WHERE id=? AND owner_id=?",
                            (body.repo_id, actor.user_id)).fetchone()
        if not owns:
            raise HTTPException(status_code=400, detail="unknown repository")
    full, prefix, digest = mint_token()
    cur = conn.execute(
        """INSERT INTO agent_tokens (agent_id, name, prefix, token_hash, scopes,
                                     repo_id, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (agent_id, body.name, prefix, digest, ",".join(body.scopes),
         body.repo_id, now()),
    )
    audit(conn, actor, "token.create", body.repo_id,
          f"{agent['name']}: {', '.join(body.scopes)}")
    return {"id": cur.lastrowid, "token": full, "prefix": prefix,
            "scopes": body.scopes, "repo_id": body.repo_id,
            "note": "copy this now — it is not stored and cannot be shown again"}


@router.delete("/agents/{agent_id}/tokens/{token_id}")
def revoke_token(agent_id: int, token_id: int,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db)):
    _own_agent(conn, actor, agent_id)
    conn.execute("UPDATE agent_tokens SET revoked=1 WHERE id=? AND agent_id=?",
                 (token_id, agent_id))
    audit(conn, actor, "token.revoke", None, f"token #{token_id}")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# runs
# --------------------------------------------------------------------------- #

@router.get("/runs")
def list_runs(actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db),
              status: str = Query(default=""), repo_id: int | None = None,
              limit: int = Query(default=50, le=200)):
    sql = """SELECT r.*, a.name AS agent_name, rp.name AS repo_name,
                    u.username AS repo_owner
             FROM agent_runs r
             JOIN agents a ON a.id = r.agent_id
             LEFT JOIN repos rp ON rp.id = r.repo_id
             LEFT JOIN users u ON u.id = rp.owner_id
             WHERE a.owner_id = ?"""
    args: list = [actor.user_id]
    if status:
        sql += " AND r.status = ?"; args.append(status)
    if repo_id:
        sql += " AND r.repo_id = ?"; args.append(repo_id)
    sql += " ORDER BY r.id DESC LIMIT ?"
    args.append(limit)
    return {"runs": [dict(r) for r in conn.execute(sql, args).fetchall()]}


@router.post("/runs", status_code=201)
def create_run(body: RunBody, actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db)):
    agent = conn.execute("SELECT * FROM agents WHERE id=? AND owner_id=?",
                         (body.agent_id, actor.user_id)).fetchone()
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    if actor.kind == "agent":
        if not actor.can("runs:write"):
            raise HTTPException(status_code=403, detail="token is missing 'runs:write'")
        if actor.id != body.agent_id:
            raise HTTPException(status_code=403,
                                detail="a token may only open runs for its own agent")

    repo = None
    if body.repo_id is not None:
        repo = conn.execute("SELECT * FROM repos WHERE id=? AND owner_id=?",
                            (body.repo_id, actor.user_id)).fetchone()
        if repo is None:
            raise HTTPException(status_code=404, detail="repository not found")
        if not actor.may_touch_repo(repo["id"]):
            raise HTTPException(status_code=403,
                                detail="token is pinned to a different repository")

    # The gate: an agent-initiated run against a guarded repo waits for a human.
    gated = actor.kind == "agent" and repo is not None and repo["agent_approval"]
    status = "awaiting_approval" if gated else "queued"

    cur = conn.execute(
        """INSERT INTO agent_runs (agent_id, repo_id, task, status, branch, created_at)
           VALUES (?,?,?,?,?,?)""",
        (body.agent_id, body.repo_id, body.task, status, body.branch, now()),
    )
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (cur.lastrowid, now(), "status",
         f"run opened by {actor.kind} '{actor.name}' — {status}"),
    )
    audit(conn, actor, "run.create", body.repo_id, body.task[:180])
    return dict(conn.execute(
        "SELECT * FROM agent_runs WHERE id=?", (cur.lastrowid,)).fetchone())


def _own_run(conn: sqlite3.Connection, actor: Actor, run_id: int) -> sqlite3.Row:
    row = conn.execute(
        """SELECT r.*, a.name AS agent_name, a.owner_id, rp.name AS repo_name,
                  u.username AS repo_owner
           FROM agent_runs r JOIN agents a ON a.id = r.agent_id
           LEFT JOIN repos rp ON rp.id = r.repo_id
           LEFT JOIN users u ON u.id = rp.owner_id
           WHERE r.id = ?""", (run_id,)).fetchone()
    if row is None or row["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="run not found")
    return row


@router.get("/runs/{run_id}")
def get_run(run_id: int, actor: Actor = Depends(current_actor),
            conn: sqlite3.Connection = Depends(get_db)):
    run = _own_run(conn, actor, run_id)
    events = conn.execute(
        "SELECT * FROM run_events WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    return {"run": dict(run), "events": [dict(e) for e in events]}


@router.post("/runs/{run_id}/events", status_code=201)
def add_event(run_id: int, body: EventBody, actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db)):
    run = _own_run(conn, actor, run_id)
    if actor.kind == "agent" and actor.id != run["agent_id"]:
        raise HTTPException(status_code=403, detail="not your run")
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), body.kind, body.message))
    return {"ok": True}


@router.post("/runs/{run_id}/status")
def set_status(run_id: int, body: RunStatusBody,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db)):
    run = _own_run(conn, actor, run_id)
    if actor.kind == "agent":
        if actor.id != run["agent_id"]:
            raise HTTPException(status_code=403, detail="not your run")
        if body.status in ("awaiting_approval", "denied"):
            raise HTTPException(status_code=403,
                                detail="only a human can move a run into that state")
        if run["status"] == "awaiting_approval":
            raise HTTPException(status_code=409,
                                detail="run is waiting for approval")
    if run["status"] in TERMINAL:
        raise HTTPException(status_code=409,
                            detail=f"run already finished ({run['status']})")

    sets = ["status = ?"]
    vals: list = [body.status]
    if body.summary:
        sets.append("summary = ?"); vals.append(body.summary)
    if body.status == "running" and not run["started_at"]:
        sets.append("started_at = ?"); vals.append(now())
    if body.status in TERMINAL:
        sets.append("finished_at = ?"); vals.append(now())
    vals.append(run_id)
    conn.execute(f"UPDATE agent_runs SET {', '.join(sets)} WHERE id=?", vals)
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), "status", f"{run['status']} -> {body.status}"))
    audit(conn, actor, f"run.{body.status}", run["repo_id"], f"run #{run_id}")
    return dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone())


@router.post("/runs/{run_id}/approve")
def approve(run_id: int, actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db)):
    run = _own_run(conn, actor, run_id)
    if run["status"] != "awaiting_approval":
        raise HTTPException(status_code=409, detail="run is not awaiting approval")
    conn.execute(
        "UPDATE agent_runs SET status='queued', approved_by=?, approved_at=? WHERE id=?",
        (actor.user_id, now(), run_id))
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), "approval", f"approved by {actor.name}"))
    audit(conn, actor, "run.approve", run["repo_id"], f"run #{run_id}")
    return dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone())


@router.post("/runs/{run_id}/deny")
def deny(run_id: int, actor: Actor = Depends(require_human),
         conn: sqlite3.Connection = Depends(get_db)):
    run = _own_run(conn, actor, run_id)
    if run["status"] not in ("awaiting_approval", "queued", "running"):
        raise HTTPException(status_code=409, detail="run is already finished")
    conn.execute(
        "UPDATE agent_runs SET status='denied', finished_at=? WHERE id=?",
        (now(), run_id))
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), "approval", f"denied by {actor.name}"))
    audit(conn, actor, "run.deny", run["repo_id"], f"run #{run_id}")
    return dict(conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone())


@router.get("/audit")
def audit_feed(actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db),
               limit: int = Query(default=100, le=500)):
    rows = conn.execute(
        """SELECT l.*, r.name AS repo_name FROM audit_log l
           LEFT JOIN repos r ON r.id = l.repo_id
           WHERE l.owner_id = ?
           ORDER BY l.id DESC LIMIT ?""", (actor.user_id, limit)).fetchall()
    return {"events": [dict(r) for r in rows]}
