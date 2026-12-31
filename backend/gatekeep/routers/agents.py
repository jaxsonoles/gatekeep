"""Agents, their scoped tokens, and their runs.

The idea that separates gatekeep from a plain forge: an agent is a first-class
account with its own narrow credentials, every run it does is a reviewable
record, and the repo owner holds an approval gate in front of the work.
"""
from __future__ import annotations

import sqlite3
from typing import Any

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from .. import community, config, notify, pipeline, prompts, runs, transcript
from .. import roles as rolelib
from ..auth import (ALL_SCOPES, Actor, audit, current_actor, mint_token,
                    require_human)
from ..db import get_db, now
from ..pin import PinHeader, demand as demand_pin

router = APIRouter(prefix="/api", tags=["agents"])

RUN_STATES = ("awaiting_approval", "queued", "running", "succeeded", "failed",
              "denied", "cancelled")
TERMINAL = ("succeeded", "failed", "denied", "cancelled")

SCOPES = ("mine", "community")


class AgentBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    provider: str = Field(default="claude-code", max_length=64)
    model: str = Field(default="", max_length=96)
    role_id: int | None = None
    # The role's CLI options this agent sets differently: roles.OVERRIDABLE.
    options: dict[str, Any] = Field(default_factory=dict)


class AgentPatch(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=96)
    status: str | None = None
    role_id: int | None = None
    # The whole set, replacing what was there. {} goes back to the role.
    options: dict[str, Any] | None = None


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


def _options(raw: dict[str, Any] | None) -> str:
    """Overrides as the column stores them, or a 400 naming the problem."""
    try:
        checked = rolelib.check_overrides(raw or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if checked.get("effort") == "ultracode" and not checked.get("allow_subagents"):
        # Not a combination the role can settle for us: whether the role allows
        # subagents can change after this is saved, so ask for it here too.
        raise HTTPException(status_code=400,
                            detail="ultracode effort runs subagents — override "
                                   "allow subagents on as well")
    return json.dumps(checked, separators=(",", ":")) if checked else ""


def _own_agent(conn: sqlite3.Connection, actor: Actor, agent_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM agents WHERE id=? AND owner_id=?",
                       (agent_id, actor.user_id)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return row


# --------------------------------------------------------------------------- #
# agents
# --------------------------------------------------------------------------- #

def _agent_json(row: sqlite3.Row) -> dict[str, Any]:
    """The owner's own view: the whole row, with the two catalog columns in the
    shape the rest of the API uses for them."""
    data = dict(row)
    data["published"] = bool(row["published"])
    data["topics"] = community.split_topics(row["topics"])
    data["options"] = rolelib.load_overrides(row["options"])
    return data


def _shared_agent(row: sqlite3.Row, *, mine: bool) -> dict[str, Any]:
    """What a published agent shows in the catalog.

    A fixed projection, never the row. An agent's row sits beside its tokens,
    its runs and what it has spent, and none of that belongs to anyone but the
    owner. What is shared is the recipe: provider, model, and the role its runs
    work under.
    """
    return {
        "id": row["id"], "name": row["name"], "description": row["description"],
        "provider": row["provider"], "model": row["model"],
        # Only what an adopter would receive — see roles.close_overrides.
        "options": rolelib.close_overrides(rolelib.load_overrides(row["options"])),
        "created_at": row["created_at"],
        "topics": community.split_topics(row["topics"]),
        "published": True, "mine": mine,
        "owner_name": row["owner_name"], "owner_accent": row["owner_accent"],
        "role_id": row["role_id"], "role_slug": row["role_slug"],
        "role_name": row["role_name"], "role_write_scope": row["role_write_scope"],
        # Whether adopting this brings the role along. An unpublished role stays
        # its owner's, so the copy arrives with no role rather than a borrowed
        # one — better an agent that plainly needs a role than one running under
        # instructions nobody agreed to share.
        "role_published": bool(row["role_published"]),
    }


def _catalog(conn: sqlite3.Connection, actor: Actor, q: str,
             topic: str) -> dict[str, Any]:
    """Agents other accounts published, plus the ones you published yourself."""
    if actor.kind != "user":
        return {"agents": [], "topics": [], "yours": []}
    if topic and not community.TOPIC_RE.match(topic):
        return {"agents": [], "topics": [], "yours": []}

    select = """SELECT a.*, u.username AS owner_name, u.accent AS owner_accent,
                       ro.slug AS role_slug, ro.name AS role_name,
                       ro.write_scope AS role_write_scope,
                       COALESCE(ro.published, 0) AS role_published
                FROM agents a JOIN users u ON u.id = a.owner_id
                LEFT JOIN agent_roles ro ON ro.id = a.role_id"""
    where = ["a.published = 1", "a.owner_id != ?"]
    args: list[Any] = [actor.user_id]
    if topic:
        where.append(community.topic_clause("a"))
        args.append(f"%,{topic},%")
    rows = conn.execute(
        f"{select} WHERE {' AND '.join(where)} ORDER BY a.id DESC", args).fetchall()
    if q:
        rows = [r for r in rows if community.matches(r, q, "name", "description")]
    yours = conn.execute(
        f"{select} WHERE a.published = 1 AND a.owner_id = ? ORDER BY a.name",
        (actor.user_id,)).fetchall()
    return {"agents": [_shared_agent(r, mine=False) for r in rows],
            "topics": community.topic_counts(rows),
            "yours": [_shared_agent(r, mine=True) for r in yours]}


@router.get("/agents")
def list_agents(actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function"),
                scope: str = Query(default="mine"), q: str = Query(default=""),
                topic: str = Query(default="")):
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"scope must be one of {SCOPES}")
    if scope == "community":
        return _catalog(conn, actor, q, topic)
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
    return {"agents": [_agent_json(r) for r in rows]}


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
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    dup = conn.execute("SELECT 1 FROM agents WHERE owner_id=? AND name=?",
                       (actor.user_id, body.name)).fetchone()
    if dup:
        raise HTTPException(status_code=409, detail="you already have an agent by that name")
    role_id = _own_role(conn, actor, body.role_id)
    options = _options(body.options)
    cur = conn.execute(
        """INSERT INTO agents (owner_id, name, description, provider, model,
                               role_id, options, status, created_at)
           VALUES (?,?,?,?,?,?,?, 'idle', ?)""",
        (actor.user_id, body.name, body.description, body.provider, body.model,
         role_id, options, now()),
    )
    audit(conn, actor, "agent.create", None, body.name)
    return _agent_json(conn.execute("SELECT * FROM agents WHERE id=?",
                                    (cur.lastrowid,)).fetchone())


@router.get("/agents/{agent_id}")
def get_agent(agent_id: int, actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    agent = _own_agent(conn, actor, agent_id)
    tokens = conn.execute(
        """SELECT t.id, t.name, t.prefix, t.scopes, t.repo_id, t.created_at,
                  t.last_used_at, t.revoked, r.name AS repo_name
           FROM agent_tokens t LEFT JOIN repos r ON r.id = t.repo_id
           WHERE t.agent_id = ? ORDER BY t.id DESC""", (agent_id,)).fetchall()
    runs = conn.execute(
        """SELECT r.*, rp.name AS repo_name FROM agent_runs r
           LEFT JOIN repos rp ON rp.id = r.repo_id
           WHERE r.agent_id = ? AND (? IS NULL OR r.repo_id = ?)
           ORDER BY r.id DESC LIMIT 50""",
        (agent_id, actor.repo_id, actor.repo_id)).fetchall()
    return {"agent": _agent_json(agent), "tokens": [dict(t) for t in tokens],
            "runs": [dict(r) for r in runs]}


@router.patch("/agents/{agent_id}")
def patch_agent(agent_id: int, body: AgentPatch,
                actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    agent = _own_agent(conn, actor, agent_id)
    fields, values = [], []
    for key in ("description", "provider", "model", "status", "role_id"):
        val = getattr(body, key)
        if val is None:
            continue
        if key == "role_id":
            val = _own_role(conn, actor, val)
        fields.append(f"{key} = ?"); values.append(val)
    if body.options is not None:
        # Human-only like the rest of this PATCH, and for the reason a role
        # edit is: an override can widen what the role lets a run do.
        fields.append("options = ?"); values.append(_options(body.options))
    if fields:
        values.append(agent_id)
        conn.execute(f"UPDATE agents SET {', '.join(fields)} WHERE id=?", values)
        audit(conn, actor, "agent.update", None,
              f"{agent['name']}: {', '.join(f.split(' =')[0] for f in fields)}")
    return _agent_json(conn.execute("SELECT * FROM agents WHERE id=?",
                                    (agent_id,)).fetchone())


@router.put("/agents/{agent_id}/publish")
def publish_agent(agent_id: int, body: community.PublishBody,
                  actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """List (or delist) this agent under Community Tools.

    Human-only like every other publish. What gets listed is the configuration,
    never the account: no token is part of a listing and nobody who adopts it is
    handed one — minting stays the human-only act it has always been.
    """
    agent = _own_agent(conn, actor, agent_id)
    topics = community.normalise_topics(body.topics)
    conn.execute("UPDATE agents SET published=?, topics=? WHERE id=?",
                 (int(body.published), ",".join(topics), agent_id))
    audit(conn, actor, "agent.publish" if body.published else "agent.unpublish",
          None, f"{agent['name']}: {', '.join(topics)}" if topics else agent["name"])
    return _agent_json(conn.execute("SELECT * FROM agents WHERE id=?",
                                    (agent_id,)).fetchone())


def _free_name(conn: sqlite3.Connection, owner_id: int, name: str) -> str:
    """The given name, or the first numbered variant this account does not use.
    Agents are unique per owner, and the whole point of a catalog is that two
    people end up with the same good name."""
    candidate, n = name[:60], 2
    while conn.execute("SELECT 1 FROM agents WHERE owner_id=? AND name=?",
                       (owner_id, candidate)).fetchone():
        candidate = f"{name[:60]}-{n}"
        n += 1
    return candidate


@router.post("/agents/{agent_id}/adopt", status_code=201)
def adopt_agent(agent_id: int, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Copy a published agent's configuration into your own account.

    An agent *is* an account, so this cannot hand one over — what is copied is
    the recipe. No token comes with it, the copy starts idle, and it carries
    none of the original's runs or history.

    Its role comes too, but only if the owner published that as well, and only
    through the closing pass an import gets: adopted instructions arrive able to
    commit nothing. A published agent pointing at an unpublished role adopts
    with no role at all.
    """
    src = conn.execute(
        """SELECT a.*, u.username AS owner_name, ro.id AS src_role_id,
                  COALESCE(ro.published, 0) AS role_published
           FROM agents a JOIN users u ON u.id = a.owner_id
           LEFT JOIN agent_roles ro ON ro.id = a.role_id
           WHERE a.id = ?""", (agent_id,)).fetchone()
    # Same reasoning as rule 4: an unpublished agent is not distinguishable
    # from one that never existed.
    if src is None or not src["published"]:
        raise HTTPException(status_code=404, detail="agent not found")
    if src["owner_id"] == actor.user_id:
        raise HTTPException(status_code=409, detail="this agent is already yours")

    role_id = None
    if src["src_role_id"] and src["role_published"]:
        role = conn.execute("SELECT * FROM agent_roles WHERE id=?",
                            (src["src_role_id"],)).fetchone()
        role_id = rolelib.adopt(conn, actor.user_id, role)

    name = _free_name(conn, actor.user_id, src["name"])
    # The overrides travel through the same closing pass the role does: any
    # that could widen what the role allows stay behind.
    kept = rolelib.close_overrides(rolelib.load_overrides(src["options"]))
    cur = conn.execute(
        """INSERT INTO agents (owner_id, name, description, provider, model,
                               role_id, options, status, created_at)
           VALUES (?,?,?,?,?,?,?, 'idle', ?)""",
        (actor.user_id, name, src["description"], src["provider"], src["model"],
         role_id, json.dumps(kept, separators=(",", ":")) if kept else "", now()))
    audit(conn, actor, "agent.adopt", None,
          f"{name} from {src['owner_name']}"
          + (" with its role" if role_id else " (no role)"))
    return _agent_json(conn.execute("SELECT * FROM agents WHERE id=?",
                                    (cur.lastrowid,)).fetchone())


@router.delete("/agents/{agent_id}")
def delete_agent(agent_id: int, actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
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
                 conn: sqlite3.Connection = Depends(get_db, scope="function"), offered: str | None = PinHeader):
    agent = _own_agent(conn, actor, agent_id)
    if body.repo_id is not None:
        owns = conn.execute("SELECT 1 FROM repos WHERE id=? AND owner_id=?",
                            (body.repo_id, actor.user_id)).fetchone()
        if not owns:
            raise HTTPException(status_code=400, detail="unknown repository")
    # A token is authority handed out, so the PIN as well as the session.
    demand_pin(conn, actor, offered)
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
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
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
              conn: sqlite3.Connection = Depends(get_db, scope="function"),
              status: str = Query(default=""), repo_id: int | None = None,
              limit: int = Query(default=50, le=200)):
    sql = """SELECT r.*, a.name AS agent_name, rp.name AS repo_name,
                    u.username AS repo_owner,
                    (SELECT COUNT(*) FROM run_prompts p
                       WHERE p.run_id = r.id AND p.decision = '') AS pending_prompts
             FROM agent_runs r
             JOIN agents a ON a.id = r.agent_id
             LEFT JOIN repos rp ON rp.id = r.repo_id
             LEFT JOIN users u ON u.id = rp.owner_id
             WHERE a.owner_id = ?"""
    args: list = [actor.user_id]
    if actor.repo_id is not None:
        sql += " AND r.repo_id = ?"; args.append(actor.repo_id)
    if status:
        sql += " AND r.status = ?"; args.append(status)
    if repo_id:
        sql += " AND r.repo_id = ?"; args.append(repo_id)
    # The same filter, summed: what this list has cost, not just what it shows.
    # NULL costs stay out of the sum — "not reported" is not zero.
    totals = conn.execute(
        f"""SELECT COUNT(*) AS runs, SUM(r.cost_usd) AS cost_usd,
                   COUNT(r.cost_usd) AS priced
            FROM ({sql}) r""", args).fetchone()
    sql += " ORDER BY r.id DESC LIMIT ?"
    args.append(limit)
    return {"runs": [dict(r) for r in conn.execute(sql, args).fetchall()],
            "spend": {"runs": totals["runs"], "cost_usd": totals["cost_usd"],
                      "priced": totals["priced"]}}


@router.post("/runs", status_code=201)
def create_run(body: RunBody, actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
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
        if body.branch == repo["default_branch"]:
            raise HTTPException(status_code=400,
                                detail="a run never works on the default branch")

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
    if gated:
        notify.emit(conn, "approval", cur.lastrowid)
    return dict(conn.execute(
        "SELECT * FROM agent_runs WHERE id=?", (cur.lastrowid,)).fetchone())


def _own_run(conn: sqlite3.Connection, actor: Actor, run_id: int) -> sqlite3.Row:
    try:
        return runs.own_run(conn, actor, run_id)
    except runs.RunNotFound:
        raise HTTPException(status_code=404, detail="run not found")


def _check_reports(actor: Actor, run: sqlite3.Row) -> None:
    """Who may say how a run is going: its owner, or its own agent holding
    the scope for it."""
    if actor.kind != "agent":
        return
    if actor.id != run["agent_id"]:
        raise HTTPException(status_code=403, detail="not your run")
    if not actor.can("runs:write"):
        raise HTTPException(status_code=403, detail="token is missing 'runs:write'")


@router.get("/runs/{run_id}")
def get_run(run_id: int, actor: Actor = Depends(current_actor),
            conn: sqlite3.Connection = Depends(get_db, scope="function"),
            after: int = Query(default=0, ge=0)):
    """The run and its log. `after` is a cursor: only events past that id, so
    a page polling a long run appends instead of re-reading the whole log."""
    run = _own_run(conn, actor, run_id)
    events = conn.execute(
        "SELECT * FROM run_events WHERE run_id=? AND id > ? ORDER BY id",
        (run_id, after)).fetchall()
    # The newest earlier run on the same card that landed a commit: what this
    # run's work can be diffed against, beyond the default branch.
    previous = None
    if run["card_id"] and run["commit_sha"]:
        previous = conn.execute(
            """SELECT id, commit_sha FROM agent_runs
               WHERE card_id=? AND id<? AND commit_sha != ''
               ORDER BY id DESC LIMIT 1""", (run["card_id"], run_id)).fetchone()
    return {"run": dict(run), "events": [dict(e) for e in events],
            "previous": dict(previous) if previous else None,
            "prompts": prompts.pending(conn, run_id)}


def _prompt_answer(conn: sqlite3.Connection, actor: Actor, run_id: int, prompt_id: int,
                   decision: str) -> dict:
    run = _own_run(conn, actor, run_id)
    try:
        row = prompts.decide(conn, actor, run, prompt_id, decision)
    except prompts.PromptNotFound:
        raise HTTPException(status_code=404, detail="prompt not found")
    except prompts.PromptState as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"prompt": dict(row)}


@router.post("/runs/{run_id}/prompts/{prompt_id}/allow")
def allow_prompt(run_id: int, prompt_id: int, actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Let one tool call go ahead. A person's, after the 404 on the run, and
    for this call only: nothing about the role or the run's policy widens."""
    return _prompt_answer(conn, actor, run_id, prompt_id, "allow")


@router.post("/runs/{run_id}/prompts/{prompt_id}/deny")
def deny_prompt(run_id: int, prompt_id: int, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return _prompt_answer(conn, actor, run_id, prompt_id, "deny")


@router.get("/runs/{run_id}/transcript")
def get_transcript(run_id: int, actor: Actor = Depends(require_human),
                   conn: sqlite3.Connection = Depends(get_db, scope="function"),
                   offset: int = Query(default=0, ge=0),
                   limit: int = Query(default=200, ge=1, le=500)):
    """The raw stream, reduced to tool calls with their results.

    A person's, not a token's: a transcript carries the contents of every
    file the agent read, which is more than any scope was meant to hand out.
    """
    run = _own_run(conn, actor, run_id)
    if not run["transcript_path"]:
        raise HTTPException(status_code=404, detail="no transcript was kept for this run")
    path = config.TRANSCRIPT_DIR / run["transcript_path"]
    if path.parent != config.TRANSCRIPT_DIR or not path.is_file():
        raise HTTPException(status_code=404, detail="the transcript file is gone")
    try:
        items, truncated = transcript.entries(path)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"could not read it: {exc}") from exc
    return {"entries": items[offset:offset + limit], "total": len(items),
            "offset": offset, "truncated": truncated,
            "tool_calls": sum(1 for e in items if e["kind"] == "tool")}


@router.post("/runs/{run_id}/next")
def run_next(run_id: int, actor: Actor = Depends(require_human),
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Move a queued run to the front of the queue. A person's call, and only
    over their own runs; the worker still caps runs per repository and never
    runs two on the same branch or the same card."""
    run = _own_run(conn, actor, run_id)
    if run["status"] != "queued":
        raise HTTPException(status_code=409, detail="only a queued run can be moved")
    top = conn.execute(
        "SELECT COALESCE(MAX(priority), 0) AS p FROM agent_runs WHERE status='queued'"
    ).fetchone()["p"]
    conn.execute("UPDATE agent_runs SET priority=? WHERE id=?", (top + 1, run_id))
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (run_id, now(), "status", f"moved to the front of the queue by {actor.name}"))
    audit(conn, actor, "run.next", run["repo_id"], f"run #{run_id}")
    return {"run": dict(conn.execute("SELECT * FROM agent_runs WHERE id=?",
                                     (run_id,)).fetchone())}


@router.post("/runs/{run_id}/again", status_code=201)
def run_again(run_id: int, actor: Actor = Depends(require_human),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Send the run's card to the same stage with the same agent, now.

    The same act as pressing the stage button: a new run, the card's current
    task with everything posted since, the agent's policy as it stands today.
    A stopped run's branch is kept, so this is also how one is continued.
    Human-only because it spends, like every dispatch a person makes.
    """
    run = _own_run(conn, actor, run_id)
    if run["status"] not in TERMINAL:
        raise HTTPException(status_code=409, detail="the run is still in flight")
    if not run["card_id"]:
        raise HTTPException(status_code=400,
                            detail="this run was not opened from a card, so there "
                                   "is nothing to send again")
    card = conn.execute("SELECT * FROM cards WHERE id=?", (run["card_id"],)).fetchone()
    if card is None:
        raise HTTPException(status_code=404, detail="the card is gone")
    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN boards b ON b.repo_id = r.id
           JOIN users u ON u.id = r.owner_id WHERE b.id=?""",
        (card["board_id"],)).fetchone()
    board = conn.execute("SELECT * FROM boards WHERE id=?",
                         (card["board_id"],)).fetchone()
    if repo is None or board is None or repo["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="run not found")
    try:
        new = pipeline.dispatch_stage(conn, repo, board, card, run["stage"] or "",
                                      actor, run["agent_id"], run["branch"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (run_id, now(), "system", f"sent again by {actor.name} as run #{new['id']}"))
    return {"run": dict(new)}


@router.get("/runs/{run_id}/evidence")
def get_evidence(run_id: int, actor: Actor = Depends(current_actor),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """What the run left, as one bundle: its summary, the check rows on the
    head it left, the diff against the base, what the card has spent, and the
    plan's own list of what proves it. The check's output is the owner's
    alone, like the command that printed it."""
    run = _own_run(conn, actor, run_id)
    return pipeline.evidence(conn, run, owner_view=actor.kind == "user")


@router.post("/runs/{run_id}/events", status_code=201)
def add_event(run_id: int, body: EventBody, actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    run = _own_run(conn, actor, run_id)
    _check_reports(actor, run)
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), body.kind, body.message))
    return {"ok": True}


@router.post("/runs/{run_id}/status")
def set_status(run_id: int, body: RunStatusBody,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    run = _own_run(conn, actor, run_id)
    _check_reports(actor, run)
    if actor.kind == "agent":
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


def _decide(conn: sqlite3.Connection, actor: Actor, run_id: int, decision: str) -> dict:
    """The web's half of a decision. The phone's half is notify.py; both are
    runs.decide, so the two can never disagree about what may be approved."""
    try:
        return dict(runs.decide(conn, actor, run_id, decision))
    except runs.RunNotFound:
        raise HTTPException(status_code=404, detail="run not found")
    except runs.RunState as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/runs/{run_id}/approve")
def approve(run_id: int, actor: Actor = Depends(require_human),
            conn: sqlite3.Connection = Depends(get_db, scope="function"), offered: str | None = PinHeader):
    """Approve spends money, so it asks for the PIN — the same one the phone
    asks for. Deny stays one click, as it is one tap. The run is looked up
    first so somebody else's run is still a 404, never a PIN prompt."""
    try:
        runs.own_run(conn, actor, run_id)
    except runs.RunNotFound:
        raise HTTPException(status_code=404, detail="run not found")
    demand_pin(conn, actor, offered)
    return _decide(conn, actor, run_id, "approve")


@router.post("/runs/{run_id}/deny")
def deny(run_id: int, actor: Actor = Depends(require_human),
         conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return _decide(conn, actor, run_id, "deny")


@router.get("/audit")
def audit_feed(actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               limit: int = Query(default=100, le=500)):
    rows = conn.execute(
        """SELECT l.*, r.name AS repo_name FROM audit_log l
           LEFT JOIN repos r ON r.id = l.repo_id
           WHERE l.owner_id = ? AND (? IS NULL OR l.repo_id = ?)
           ORDER BY l.id DESC LIMIT ?""",
        (actor.user_id, actor.repo_id, actor.repo_id, limit)).fetchall()
    return {"events": [dict(r) for r in rows]}
