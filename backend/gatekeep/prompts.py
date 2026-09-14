"""Tool prompts: a run asking a person whether one tool call may go ahead.

One row per question. The relay opens it, the owner answers it — on the web
with the input in front of them, or from the phone with Deny only, since a
message never carries the agent's words (rule 20) and allowing blind is not
allowing. Either way the decision is one function, audited, as the person.

A prompt belongs to a running run and nothing else: the run's relay token is
minted when it starts and cleared when it ends, and whatever is still open at
the end is closed as denied, so no answer is ever read by a run that has
already finished.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from .auth import Actor, audit
from .db import now

MAX_INPUT_CHARS = 20000


class PromptNotFound(Exception):
    pass


class PromptState(Exception):
    pass


def open_prompt(conn: sqlite3.Connection, run_id: int, tool_name: str,
                tool_input: Any) -> sqlite3.Row:
    text = json.dumps(tool_input, indent=2, ensure_ascii=False, sort_keys=True)
    if len(text) > MAX_INPUT_CHARS:
        text = text[:MAX_INPUT_CHARS] + "\n… truncated …"
    cur = conn.execute(
        """INSERT INTO run_prompts (run_id, tool_name, input, created_at)
           VALUES (?,?,?,?)""", (run_id, tool_name[:80], text, now()))
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (run_id, now(), "prompt",
         f"asked to use {tool_name[:80]}({summary(tool_input)}) — waiting for you"))
    return conn.execute("SELECT * FROM run_prompts WHERE id=?", (cur.lastrowid,)).fetchone()


def auto_allow(conn: sqlite3.Connection, run: sqlite3.Row, tool_name: str,
               tool_input: Any, *, reason: str = "safe-list") -> sqlite3.Row:
    """Settle a call without asking, the moment it arrives. Nobody decided, so
    the actor is gatekeep — audited and logged the same as a person's answer
    would be, so what a run did without asking is still answerable afterwards.

    `reason` distinguishes the two ways a call ends up here: `"safe-list"` is
    autoapprove.classify recognising this one call; `"auto_mode"` is the repo
    settling every call. Same event, different wording and a different audit
    action, so a reviewer can tell which one let a given call through."""
    text = json.dumps(tool_input, indent=2, ensure_ascii=False, sort_keys=True)
    if len(text) > MAX_INPUT_CHARS:
        text = text[:MAX_INPUT_CHARS] + "\n… truncated …"
    ts = now()
    cur = conn.execute(
        """INSERT INTO run_prompts (run_id, tool_name, input, decision, via,
                                    answered_at, created_at)
           VALUES (?,?,?,'allow','auto',?,?)""",
        (run["id"], tool_name[:80], text, ts, ts))
    action, wording = {
        "safe-list": ("run.prompt.auto", "matched the safe list, nobody was asked"),
        "auto_mode": ("run.prompt.auto_mode", "auto mode is on, nobody was asked"),
    }[reason]
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (run["id"], now(), "prompt",
         f"{tool_name[:80]}({summary(tool_input)}) allowed automatically — {wording}"))
    owner_id = conn.execute("SELECT owner_id FROM repos WHERE id=?",
                            (run["repo_id"],)).fetchone()["owner_id"]
    audit(conn, Actor(kind="system", id=0, name="gatekeep", user_id=owner_id),
          action, run["repo_id"], f"run #{run['id']}: {tool_name[:80]}")
    return conn.execute("SELECT * FROM run_prompts WHERE id=?", (cur.lastrowid,)).fetchone()


def summary(tool_input: Any, limit: int = 120) -> str:
    """The one argument worth a glance, the way the run log shows a tool."""
    if isinstance(tool_input, dict):
        for key in ("command", "file_path", "path", "pattern", "url"):
            if isinstance(tool_input.get(key), str):
                return tool_input[key][:limit]
    return ""


def pending(conn: sqlite3.Connection, run_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM run_prompts WHERE run_id=? AND decision='' ORDER BY id",
        (run_id,)).fetchall()
    return [dict(r) for r in rows]


def load(conn: sqlite3.Connection, run_id: int, prompt_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM run_prompts WHERE id=? AND run_id=?",
                       (prompt_id, run_id)).fetchone()
    if row is None:
        raise PromptNotFound("prompt not found")
    return row


def decide(conn: sqlite3.Connection, actor: Actor, run: sqlite3.Row, prompt_id: int,
           decision: str, via: str = "", message: str = "") -> sqlite3.Row:
    """Answer one prompt on one of the actor's own runs. The caller has already
    done the 404 (runs.own_run), so a stranger's prompt never reaches here."""
    from . import notify

    if decision not in ("allow", "deny"):
        raise ValueError(decision)
    row = load(conn, run["id"], prompt_id)
    if row["decision"]:
        raise PromptState("already answered")
    if run["status"] != "running":
        raise PromptState("the run is no longer waiting")
    conn.execute(
        """UPDATE run_prompts SET decision=?, message=?, answered_at=?, answered_by=?,
                  via=? WHERE id=?""",
        (decision, message[:500], now(), actor.user_id, via, prompt_id))
    suffix = f" via {via}" if via else ""
    verb = "allowed" if decision == "allow" else "denied"
    conn.execute(
        "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
        (run["id"], now(), "prompt", f"{row['tool_name']} {verb} by {actor.name}{suffix}"))
    audit(conn, actor, f"run.prompt.{decision}", run["repo_id"],
          f"run #{run['id']}: {row['tool_name']}{suffix}")
    notify.settle_prompt(conn, prompt_id, f"{verb.capitalize()} by {actor.name}")
    return conn.execute("SELECT * FROM run_prompts WHERE id=?", (prompt_id,)).fetchone()


def expire(conn: sqlite3.Connection, run_id: int, prompt_id: int | None = None,
           why: str = "no answer in time") -> int:
    """Close what is still open as denied. Nobody's decision, so no actor and
    no audit row; the run log says what happened."""
    where, args = ["run_id=?", "decision=''"], [run_id]
    if prompt_id is not None:
        where.append("id=?"); args.append(prompt_id)
    rows = conn.execute(f"SELECT id, tool_name FROM run_prompts WHERE {' AND '.join(where)}",
                        args).fetchall()
    for r in rows:
        conn.execute(
            "UPDATE run_prompts SET decision='deny', message=?, answered_at=? WHERE id=?",
            (why, now(), r["id"]))
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), "prompt", f"{r['tool_name']} denied — {why}"))
        from . import notify
        notify.settle_prompt(conn, r["id"], f"Denied — {why}")
    return len(rows)
