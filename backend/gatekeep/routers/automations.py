"""Automations — a standing instruction, set up once and fired on a trigger by
`automations.Scheduler`.

Creating, editing, enabling and deleting one are all `require_human`: an
automation fires on its own from then on, and deciding that a schedule may
open runs unattended is the same class of authority as approving one (rule 1).
That covers what a 'task' automation is allowed to reach, too — the agent it
spends and whether it may read or write a repository are set here and nowhere
else, so no token can widen them. Reading your own is not gated the same way —
an agent may look, the way it may read a card — but nothing here lets an agent
make one fire.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import automations as autolib
from .. import community
from ..auth import Actor, audit, current_actor, require_human
from ..db import get_db, now

router = APIRouter(prefix="/api/automations", tags=["automations"])

SCOPES = ("mine", "community")


class AutomationBody(BaseModel):
    # Optional: a 'task' that reaches nothing has no repository to name. A
    # 'card' does, and `_settle` refuses one without it.
    repo_id: int | None = None
    agent_id: int | None = None
    name: str = Field(min_length=1, max_length=120)
    task: str = Field(min_length=1, max_length=20000)
    mode: str = Field(default="task")
    access: str = Field(default="none")
    stage: str = Field(default="implement")
    trigger_kind: str = Field(default="daily")
    trigger_event: str = Field(default="")
    run_time: str = Field(default="09:00")
    enabled: bool = True


class AutomationPatch(BaseModel):
    repo_id: int | None = None
    agent_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    task: str | None = Field(default=None, min_length=1, max_length=20000)
    mode: str | None = None
    access: str | None = None
    stage: str | None = None
    trigger_kind: str | None = None
    trigger_event: str | None = None
    run_time: str | None = None
    enabled: bool | None = None


def _load(conn: sqlite3.Connection, automation_id: int, actor: Actor) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM automations WHERE id=?", (automation_id,)).fetchone()
    if row is None or row["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="automation not found")
    return row


def _readable(conn: sqlite3.Connection, automation_id: int, actor: Actor) -> sqlite3.Row:
    """One you own, or one somebody published. Read only, the same shape as
    `roles._readable` — an unpublished automation belonging to someone else
    404s rather than 403s (rule 4)."""
    row = conn.execute(
        """SELECT a.*, u.username AS owner_name, u.accent AS owner_accent
           FROM automations a JOIN users u ON u.id = a.owner_id
           WHERE a.id = ?""", (automation_id,)).fetchone()
    if (row is None or (row["owner_id"] != actor.user_id and not row["published"])
            or not actor.may_touch_repo(row["repo_id"])):
        raise HTTPException(status_code=404, detail="automation not found")
    return row


def _check_repo(conn: sqlite3.Connection, repo_id: int, actor: Actor) -> None:
    if not conn.execute("SELECT 1 FROM repos WHERE id=? AND owner_id=?",
                        (repo_id, actor.user_id)).fetchone():
        raise HTTPException(status_code=404, detail="repository not found")


def _check_agent(conn: sqlite3.Connection, agent_id: int, actor: Actor) -> None:
    if not conn.execute("SELECT 1 FROM agents WHERE id=? AND owner_id=?",
                        (agent_id, actor.user_id)).fetchone():
        raise HTTPException(status_code=404, detail="agent not found")


def _settle(conn: sqlite3.Connection, merged: dict[str, Any],
            actor: Actor) -> dict[str, Any]:
    """Validate what the whole row would become, not the fields that moved.

    A patch that changes only `mode` can make the rest of the row wrong, so
    every check runs against the merged result. Ownership of the repository and
    the agent is checked here too: what a run may reach is set through this
    router and nowhere else.
    """
    try:
        merged["mode"] = autolib.validate_mode(merged["mode"])
        merged["access"] = autolib.validate_access(merged["access"])
        merged["stage"] = autolib.validate_stage(merged["stage"])
        merged["run_time"] = autolib.validate_time(merged["run_time"])
        merged["trigger_kind"], merged["trigger_event"] = autolib.validate_trigger(
            merged["trigger_kind"], merged["trigger_event"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if merged["repo_id"] is not None:
        _check_repo(conn, merged["repo_id"], actor)
    if merged["agent_id"] is not None:
        _check_agent(conn, merged["agent_id"], actor)
    if merged["mode"] == "card" and merged["repo_id"] is None:
        raise HTTPException(status_code=400,
                            detail="a card automation needs a repository")
    if merged["mode"] == "card":
        # Nothing about a run from a board is set here: the stage's agent and
        # what it may write come from the board's pipeline.
        merged["agent_id"], merged["access"] = None, "none"
    return merged


def _catalog(conn: sqlite3.Connection, actor: Actor, q: str,
            topic: str) -> dict[str, Any]:
    if actor.kind != "user":
        return {"automations": [], "topics": [], "yours": []}
    if topic and not community.TOPIC_RE.match(topic):
        return {"automations": [], "topics": [], "yours": []}

    where = ["a.published = 1", "a.owner_id != ?"]
    args: list[Any] = [actor.user_id]
    if topic:
        where.append(community.topic_clause("a"))
        args.append(f"%,{topic},%")
    rows = conn.execute(
        f"""SELECT a.*, u.username AS owner_name, u.accent AS owner_accent
            FROM automations a JOIN users u ON u.id = a.owner_id
            WHERE {' AND '.join(where)} ORDER BY a.updated_at DESC""",
        args).fetchall()
    if q:
        rows = [r for r in rows if community.matches(r, q, "name", "task")]
    yours = conn.execute(
        """SELECT a.*, u.username AS owner_name, u.accent AS owner_accent
           FROM automations a JOIN users u ON u.id = a.owner_id
           WHERE a.owner_id = ? AND a.published = 1 ORDER BY a.name""",
        (actor.user_id,)).fetchall()
    return {"automations": [autolib.automation_json(r, mine=False, catalog=True) for r in rows],
            "topics": community.topic_counts(rows),
            "yours": [autolib.automation_json(r, catalog=True) for r in yours]}


@router.get("")
def list_automations(actor: Actor = Depends(current_actor),
                     conn: sqlite3.Connection = Depends(get_db, scope="function"),
                     scope: str = Query(default="mine"), q: str = Query(default=""),
                     topic: str = Query(default="")):
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"scope must be one of {SCOPES}")
    if scope == "community":
        return _catalog(conn, actor, q, topic)
    rows = conn.execute(
        """SELECT a.*, r.name AS repo_name, u.username AS repo_owner,
                  ag.name AS agent_name
           FROM automations a
           LEFT JOIN repos r ON r.id = a.repo_id
           LEFT JOIN users u ON u.id = r.owner_id
           LEFT JOIN agents ag ON ag.id = a.agent_id
           WHERE a.owner_id=? AND (? IS NULL OR a.repo_id=?)
           ORDER BY a.created_at DESC""",
        (actor.user_id, actor.repo_id, actor.repo_id)).fetchall()
    return {"automations": [
        autolib.automation_json(r, problem=autolib.blocker(conn, r)) for r in rows]}


@router.get("/{automation_id}")
def get_automation(automation_id: int, actor: Actor = Depends(current_actor),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _readable(conn, automation_id, actor)
    mine = row["owner_id"] == actor.user_id
    return autolib.automation_json(row, mine=mine, catalog=not mine,
                                   problem=autolib.blocker(conn, row) if mine else "")


@router.post("", status_code=201)
def create_automation(body: AutomationBody, actor: Actor = Depends(require_human),
                      conn: sqlite3.Connection = Depends(get_db, scope="function")):
    m = _settle(conn, body.model_dump(), actor)
    ts = now()
    next_run, last_event_id = autolib.schedule_fields(
        conn, m["trigger_kind"], m["run_time"], body.enabled)
    cur = conn.execute(
        """INSERT INTO automations (owner_id, repo_id, agent_id, name, task, mode,
                                    access, stage, trigger_kind, trigger_event,
                                    run_time, enabled, published, topics, origin_id,
                                    last_run_at, next_run_at, last_event_id,
                                    created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,'',NULL,NULL,?,?,?,?)""",
        (actor.user_id, m["repo_id"], m["agent_id"], m["name"], m["task"], m["mode"],
         m["access"], m["stage"], m["trigger_kind"], m["trigger_event"],
         m["run_time"], int(body.enabled), next_run, last_event_id, ts, ts))
    audit(conn, actor, "automation.create", m["repo_id"],
          f"{m['name']} ({m['mode']})"
          + (f", {m['access']} access" if m["mode"] == "task" and m["repo_id"] else ""))
    row = conn.execute("SELECT * FROM automations WHERE id=?", (cur.lastrowid,)).fetchone()
    return autolib.automation_json(row, problem=autolib.blocker(conn, row))


@router.patch("/{automation_id}")
def update_automation(automation_id: int, body: AutomationPatch,
                      actor: Actor = Depends(require_human),
                      conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, automation_id, actor)
    fields: dict[str, Any] = body.model_dump(exclude_unset=True)
    # An explicit null clears the repository or the agent; a field left out
    # keeps what the row has. Everything else ignores a null, because the
    # patch model uses one to mean "not sent".
    merged = {**dict(row), **{k: v for k, v in fields.items() if v is not None}}
    for key in ("repo_id", "agent_id"):
        if key in fields and fields[key] is None:
            merged[key] = None
    if fields.get("enabled") is not None:
        merged["enabled"] = int(fields["enabled"])
    merged = _settle(conn, merged, actor)
    # Any edit that touches whether, when or on what this fires gets a fresh
    # schedule and a fresh event cursor, computed from now — simpler and safer
    # than reasoning about which particular field moved.
    merged["next_run_at"], merged["last_event_id"] = autolib.schedule_fields(
        conn, merged["trigger_kind"], merged["run_time"], bool(merged["enabled"]))
    conn.execute(
        """UPDATE automations SET repo_id=?, agent_id=?, name=?, task=?, mode=?,
                  access=?, stage=?, trigger_kind=?, trigger_event=?, run_time=?,
                  enabled=?, next_run_at=?, last_event_id=?, updated_at=?
           WHERE id=?""",
        (merged["repo_id"], merged["agent_id"], merged["name"], merged["task"],
         merged["mode"], merged["access"], merged["stage"], merged["trigger_kind"],
         merged["trigger_event"], merged["run_time"], int(merged["enabled"]),
         merged["next_run_at"], merged["last_event_id"], now(), automation_id))
    audit(conn, actor, "automation.edit", merged["repo_id"], merged["name"])
    updated = conn.execute("SELECT * FROM automations WHERE id=?",
                           (automation_id,)).fetchone()
    return autolib.automation_json(updated, problem=autolib.blocker(conn, updated))


@router.delete("/{automation_id}", status_code=204)
def delete_automation(automation_id: int, actor: Actor = Depends(require_human),
                      conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _load(conn, automation_id, actor)
    conn.execute("DELETE FROM automations WHERE id=?", (automation_id,))
    audit(conn, actor, "automation.delete", row["repo_id"], row["name"])


@router.put("/{automation_id}/publish")
def publish_automation(automation_id: int, body: community.PublishBody,
                       actor: Actor = Depends(require_human),
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """List (or delist) this automation under Community Tools. Its own
    endpoint rather than a field on the patch, the same reasoning
    `roles.publish_role` documents: listing hands the recipe to every other
    account on the instance, which is authority leaving this one."""
    row = _load(conn, automation_id, actor)
    topics = community.normalise_topics(body.topics)
    conn.execute(
        "UPDATE automations SET published=?, topics=?, updated_at=? WHERE id=?",
        (int(body.published), ",".join(topics), now(), automation_id))
    audit(conn, actor, "automation.publish" if body.published else "automation.unpublish",
          row["repo_id"], f"{row['name']}: {', '.join(topics)}" if topics else row["name"])
    updated = conn.execute("SELECT * FROM automations WHERE id=?",
                           (automation_id,)).fetchone()
    return autolib.automation_json(updated, problem=autolib.blocker(conn, updated))


@router.post("/{automation_id}/adopt", status_code=201)
def adopt_automation(automation_id: int, actor: Actor = Depends(require_human),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Copy a published automation into your own library, closed — see
    `automations.close_automation`. You pick the repository and turn it on
    yourself; the author's is never carried across."""
    src = _readable(conn, automation_id, actor)
    if src["owner_id"] == actor.user_id:
        raise HTTPException(status_code=409, detail="this automation is already yours")
    new_id = autolib.adopt(conn, actor.user_id, src)
    row = conn.execute("SELECT * FROM automations WHERE id=?", (new_id,)).fetchone()
    audit(conn, actor, "automation.adopt", None,
          f"{row['name']} from {src['owner_name']}")
    return autolib.automation_json(row, problem=autolib.blocker(conn, row))


@router.post("/{automation_id}/run", status_code=202)
def run_automation_now(automation_id: int, actor: Actor = Depends(require_human),
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Fire it right now, outside its schedule — for trying one out, or for not
    waiting until tomorrow morning. Still require_human: this is a person
    deciding a run should start, same as pressing Dispatch on a card."""
    row = _load(conn, automation_id, actor)
    problem = autolib.blocker(conn, row)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    audit(conn, actor, "automation.run_now", row["repo_id"], row["name"])
    autolib.fire(conn, row)
    updated = conn.execute("SELECT * FROM automations WHERE id=?",
                           (automation_id,)).fetchone()
    return autolib.automation_json(updated, problem=autolib.blocker(conn, updated))
