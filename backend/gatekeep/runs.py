"""Deciding a run: approve or deny.

One code path whichever surface asked — the web page or a button on a phone —
so the state check, the run event and the audit row cannot drift apart. The
router turns the exceptions into status codes; the phone turns them into a
one-line reply.
"""
from __future__ import annotations

import sqlite3

from .auth import Actor, audit
from .db import now


class RunNotFound(Exception):
    pass


class RunState(Exception):
    pass


def own_run(conn: sqlite3.Connection, actor: Actor, run_id: int) -> sqlite3.Row:
    row = conn.execute(
        """SELECT r.*, a.name AS agent_name, a.owner_id, rp.name AS repo_name,
                  u.username AS repo_owner
           FROM agent_runs r JOIN agents a ON a.id = r.agent_id
           LEFT JOIN repos rp ON rp.id = r.repo_id
           LEFT JOIN users u ON u.id = rp.owner_id
           WHERE r.id = ?""", (run_id,)).fetchone()
    if (row is None or row["owner_id"] != actor.user_id
            or not actor.may_touch_repo(row["repo_id"])):
        raise RunNotFound("run not found")
    return row


def decide(conn: sqlite3.Connection, actor: Actor, run_id: int, decision: str,
           via: str = "") -> sqlite3.Row:
    """Approve or deny one of the actor's own runs. `via` names the surface
    when it was not the web, so the audit row says a phone did it."""
    from . import notify

    run = own_run(conn, actor, run_id)
    if decision == "approve":
        if run["status"] != "awaiting_approval":
            raise RunState("run is not awaiting approval")
        conn.execute(
            "UPDATE agent_runs SET status='queued', approved_by=?, approved_at=? WHERE id=?",
            (actor.user_id, now(), run_id))
        verb = "approved"
    elif decision == "deny":
        if run["status"] not in ("awaiting_approval", "queued", "running"):
            raise RunState("run is already finished")
        conn.execute("UPDATE agent_runs SET status='denied', finished_at=? WHERE id=?",
                     (now(), run_id))
        if run["card_id"]:
            # Queued no more, so not in Ready: back to where a person decides.
            from .pipeline import land
            land(conn, run["card_id"], "backlog")
        verb = "denied"
    else:
        raise ValueError(decision)
    suffix = f" via {via}" if via else ""
    conn.execute("INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                 (run_id, now(), "approval", f"{verb} by {actor.name}{suffix}"))
    audit(conn, actor, f"run.{decision}", run["repo_id"], f"run #{run_id}{suffix}")
    notify.settle(conn, run_id, f"{verb.capitalize()} by {actor.name}")
    return conn.execute("SELECT * FROM agent_runs WHERE id=?", (run_id,)).fetchone()
