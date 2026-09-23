"""Checks: what gatekeep ran against a commit, and what it said.

A check row binds a verdict to a head SHA. Before this table the only record
of "the tests passed" was a column on the run and a sentence in the pull
body, and both stopped being true the moment somebody pushed. Now the pull
asks: is there a passed batch on the tip as it is right now? A new commit has
no rows, and that reads as "not checked", never as "passed once".

A batch is the set of checks one worktree ran together. A run's batch is
`run-<id>`; a queued job's is its own token. Readiness reads the newest batch
on a head and every row in it has to have passed.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from . import gitcmd
from .db import now

# What a stored output may hold: the start and the end of what the command
# printed, the same shape the run log keeps (worker.VERIFY_HEAD_LINES).
OUTPUT_MAX_CHARS = 12000

# Worst first. A batch's status is the worst of its rows, in this order,
# because it decides whether the loop tries again: a check that timed out or
# could not start would do the same thing next pass (rule 22).
SEVERITY = ("timeout", "error", "failed", "running", "queued", "passed")


def clip_output(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= OUTPUT_MAX_CHARS:
        return text
    half = OUTPUT_MAX_CHARS // 2
    return text[:half] + "\n… cut …\n" + text[-half:]


def record(conn: sqlite3.Connection, *, repo_id: int, kind: str, name: str,
           head_sha: str, base_sha: str, status: str, exit_code: int | None,
           output: str = "", run_id: int | None = None, pull_id: int | None = None,
           batch: str = "", started_at: str | None = None) -> sqlite3.Row:
    """One finished check, as a row."""
    ts = now()
    cur = conn.execute(
        """INSERT INTO checks (repo_id, pull_id, run_id, kind, name, batch, head_sha,
                               base_sha, status, exit_code, output, created_at,
                               started_at, finished_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (repo_id, pull_id, run_id, kind, name, batch or (f"run-{run_id}" if run_id else ""),
         head_sha, base_sha, status, exit_code, clip_output(output), ts,
         started_at or ts, ts))
    return conn.execute("SELECT * FROM checks WHERE id=?", (cur.lastrowid,)).fetchone()


def batch_status(rows: list[sqlite3.Row]) -> str:
    """The one word for a batch: 'passed' only when every row passed, else the
    worst row's word, 'none' for no rows at all."""
    if not rows:
        return "none"
    statuses = {r["status"] for r in rows}
    for word in SEVERITY:
        if word in statuses:
            return word
    return "none"


def newest_batch(conn: sqlite3.Connection, repo_id: int,
                 head_sha: str) -> list[sqlite3.Row]:
    """Every row of the newest batch on this head, in the order they ran."""
    if not head_sha:
        return []
    latest = conn.execute(
        """SELECT batch FROM checks WHERE repo_id=? AND head_sha=?
           ORDER BY id DESC LIMIT 1""", (repo_id, head_sha)).fetchone()
    if latest is None:
        return []
    return conn.execute(
        "SELECT * FROM checks WHERE repo_id=? AND head_sha=? AND batch=? ORDER BY id",
        (repo_id, head_sha, latest["batch"])).fetchall()


def head_status(conn: sqlite3.Connection, repo_id: int, head_sha: str) -> str:
    return batch_status(newest_batch(conn, repo_id, head_sha))


def to_json(row: sqlite3.Row, *, owner_view: bool) -> dict[str, Any]:
    d = {k: row[k] for k in ("id", "kind", "name", "batch", "head_sha", "base_sha",
                             "status", "exit_code", "run_id", "pull_id",
                             "created_at", "started_at", "finished_at")}
    # The output of an unsandboxed command can name local paths, like the
    # command itself (access.repo_json), so it is the owner's alone.
    d["output"] = row["output"] if owner_view else ""
    return d


def pull_state(conn: sqlite3.Connection, repo: sqlite3.Row, pull: sqlite3.Row,
               *, owner_view: bool = False) -> dict[str, Any]:
    """What the pull's current tip has been checked with, or why not.

    `status` is the newest batch's word on the head as it is now, with two
    more answers a batch cannot give: 'stale' when the branch or the base has
    moved past the last check, and 'none' when nothing was ever checked. Both
    count as not passed for anything that reads this. Computed on every read,
    never stored: a stored "passed" is the thing this table replaced.
    """
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    head = base = ""
    try:
        head = gitcmd.resolve(git_dir, pull["head_branch"])
        base = gitcmd.resolve(git_dir, pull["base_branch"])
    except gitcmd.GitError:
        pass
    rows = newest_batch(conn, repo["id"], head)
    status = batch_status(rows)
    stale_base = bool(rows) and any(r["base_sha"] and r["base_sha"] != base for r in rows)
    if status == "none":
        # Anything ever checked on this branch means the tip has moved since.
        # A run's row predates the pull it led to, so the branch is matched
        # through the run as well as through the pull.
        earlier = conn.execute(
            """SELECT 1 FROM checks c LEFT JOIN agent_runs r ON r.id = c.run_id
               WHERE c.repo_id=? AND (c.pull_id=? OR (r.repo_id=? AND r.branch=?))
               LIMIT 1""",
            (repo["id"], pull["id"], repo["id"], pull["head_branch"])).fetchone()
        if earlier is not None:
            status = "stale"
    elif stale_base and status == "passed":
        status = "stale"
    return {
        "status": status,
        "head_sha": head,
        "base_sha": base,
        "stale_base": stale_base,
        "checks": [to_json(r, owner_view=owner_view) for r in rows],
        "checked_at": rows[-1]["finished_at"] if rows else None,
        "run_id": rows[-1]["run_id"] if rows else None,
    }
