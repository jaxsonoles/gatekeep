"""Checks: what gatekeep ran against a commit, and what it said.

A check row binds a verdict to a head SHA. Before this table the only record
of "the tests passed" was a column on the run and a sentence in the pull
body, and both stopped being true the moment somebody pushed. Now the pull
asks: is there a passed batch on the tip as it is right now? A new commit has
no rows, and that reads as "not checked", never as "passed once".

A batch is the set of checks one worktree ran together. A run's batch is
`run-<id>`; a queued job's is its own token. Readiness reads the newest batch
on a head and every row in it has to have passed.

What runs is decided by `plan`: the repository's `.gatekeep/checks.toml`,
read from the *base* branch and never from the head under test, so the
branch being checked can never choose the command that checks it (rule 13);
the saved verify command when there is no file; and an app's boot check
after either. A queued batch runs the same plan with no CLI at all, in a
detached worktree of the head, when a push moves a pull's branch or its base.
"""
from __future__ import annotations

import re
import secrets
import sqlite3
import tomllib
from typing import Any, NamedTuple

from . import config, gitcmd
from .db import cursor, now

CHECKS_FILE = ".gatekeep/checks.toml"
MAX_CHECKS = 20
MAX_COMMAND = 500
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
# Names gatekeep gives the checks it adds itself; a file may not take them.
RESERVED_NAMES = ("verify", "boot", "endpoints", "checks.toml")


class Check(NamedTuple):
    name: str
    command: str
    timeout: int = 0            # 0 is VERIFY_TIMEOUT_SECONDS; never above it
    kind: str = "check"
    # A file that could not be read is one check that never runs: it is
    # recorded with this text as its output and 'error' as its verdict.
    error: str = ""


def parse_checks(text: str) -> list[Check]:
    """The checks a `.gatekeep/checks.toml` declares. Raises ValueError with
    a sentence a person can act on; the caller turns that into a failed
    check rather than a pass."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"not valid TOML: {exc}") from None
    items = data.get("check")
    if not isinstance(items, list) or not items:
        raise ValueError("no [[check]] tables")
    if len(items) > MAX_CHECKS:
        raise ValueError(f"more than {MAX_CHECKS} checks")
    out: list[Check] = []
    seen: set[str] = set()
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"check {i} is not a table")
        name = item.get("name")
        run = item.get("run")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"check {i}: name must be letters, digits, . _ - (40 max)")
        if name in RESERVED_NAMES or name in seen:
            raise ValueError(f"check {i}: the name {name!r} is taken")
        if not isinstance(run, str) or not run.strip() or len(run) > MAX_COMMAND:
            raise ValueError(f"check {name!r}: run must be one command of at most "
                             f"{MAX_COMMAND} characters")
        timeout = item.get("timeout", 0)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 0:
            raise ValueError(f"check {name!r}: timeout must be a whole number of seconds")
        seen.add(name)
        out.append(Check(name, run.strip(),
                         min(timeout, config.VERIFY_TIMEOUT_SECONDS), "check"))
    return out


def file_checks(git_dir, base_ref: str) -> list[Check] | None:
    """The checks file as it is on `base_ref`, parsed. None when there is no
    file; one erroring check when there is one that cannot be read."""
    try:
        raw = gitcmd.raw_blob(git_dir, base_ref, CHECKS_FILE)
    except gitcmd.GitError:
        return None
    try:
        return parse_checks(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        return [Check("checks.toml", "", 0, "check",
                      f"{CHECKS_FILE} on {base_ref} could not be used: {exc}")]


def plan(repo: sqlite3.Row, git_dir, base_ref: str) -> list[Check]:
    """What checks this commit gets, in order. The file is read from the base
    branch; the saved verify command stands in when there is none; an app's
    boot check comes last either way and nothing in the repository can drop
    it (apps.check_command's reasoning)."""
    from . import apps

    found = file_checks(git_dir, base_ref)
    if found is None:
        command = (repo["verify_cmd"] or "").strip()
        found = [Check("verify", command, 0, "verify")] if command else []
    if repo["is_app"]:
        found.append(Check("boot", apps.SMOKE_CMD, 0, "boot"))
    return found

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


# --------------------------------------------------------------------------- #
# queued batches — a check with no run behind it
# --------------------------------------------------------------------------- #

def queue_batch(conn: sqlite3.Connection, repo: sqlite3.Row, git_dir,
                pull: sqlite3.Row, head_sha: str, base_sha: str) -> str | None:
    """Queue this pull's checks on (head, base), once. Returns the batch, or
    None when the pair was already queued or checked, or there is nothing to
    run. The commands are copied in now, from the base as it is now: the
    worker runs what a person had landed at the moment the base moved."""
    if not head_sha or not base_sha:
        return None
    if conn.execute(
            """SELECT 1 FROM checks WHERE repo_id=? AND pull_id=? AND head_sha=?
               AND base_sha=? LIMIT 1""",
            (repo["id"], pull["id"], head_sha, base_sha)).fetchone():
        return None
    todo = plan(repo, git_dir, base_sha)
    if not todo:
        return None
    batch = f"job-{secrets.token_hex(6)}"
    ts = now()
    for check in todo:
        conn.execute(
            """INSERT INTO checks (repo_id, pull_id, kind, name, batch, head_sha,
                                   base_sha, status, command, timeout, output,
                                   created_at)
               VALUES (?,?,?,?,?,?,?,'queued',?,?,?,?)""",
            (repo["id"], pull["id"], check.kind, check.name, batch, head_sha,
             base_sha, check.command, check.timeout, check.error, ts))
    return batch


def after_push(conn: sqlite3.Connection, repo: sqlite3.Row, changed: list[str]) -> int:
    """Called by whatever moved a ref: a push, a merge. Every open pull whose
    head or base is among `changed` gets one batch on its current (head,
    base) pair. Returns how many were queued. Nothing runs here; the worker
    takes a batch like a run, which is what bounds it."""
    moved = {r.removeprefix("refs/heads/") for r in changed}
    if not moved:
        return 0
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    queued = 0
    for pull in conn.execute(
            "SELECT * FROM pulls WHERE repo_id=? AND state='open' ORDER BY number",
            (repo["id"],)).fetchall():
        if pull["head_branch"] not in moved and pull["base_branch"] not in moved:
            continue
        try:
            head = gitcmd.resolve(git_dir, pull["head_branch"])
            base = gitcmd.resolve(git_dir, pull["base_branch"])
        except gitcmd.GitError:
            continue
        if queue_batch(conn, repo, git_dir, pull, head, base):
            queued += 1
    return queued


def claim_batch() -> list[sqlite3.Row]:
    """Take the oldest queued batch, all of its rows at once. Empty when there
    is none. The UPDATE is the lock, as `worker.claim_next`'s is."""
    with cursor() as conn:
        oldest = conn.execute(
            "SELECT batch FROM checks WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if oldest is None:
            return []
        changed = conn.execute(
            "UPDATE checks SET status='running', started_at=? WHERE batch=? AND status='queued'",
            (now(), oldest["batch"])).rowcount
        if not changed:
            return []
        return conn.execute("SELECT * FROM checks WHERE batch=? ORDER BY id",
                            (oldest["batch"],)).fetchall()


def finish_row(row_id: int, status: str, exit_code: int | None, output: str) -> None:
    with cursor() as conn:
        conn.execute(
            """UPDATE checks SET status=?, exit_code=?, output=?, finished_at=?
               WHERE id=?""", (status, exit_code, clip_output(output), now(), row_id))


def queued_count(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(DISTINCT batch) FROM checks WHERE status='queued'").fetchone()[0]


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
    """Every row of the newest batch on this head, in the order they ran.
    The endpoint check is its own verdict on the head, from a run of its
    own, so it is read by `endpoints_status` and never mistaken for the
    newest batch of the repository's checks."""
    if not head_sha:
        return []
    latest = conn.execute(
        """SELECT batch FROM checks WHERE repo_id=? AND head_sha=? AND kind != 'endpoints'
           ORDER BY id DESC LIMIT 1""", (repo_id, head_sha)).fetchone()
    if latest is None:
        return []
    return conn.execute(
        """SELECT * FROM checks WHERE repo_id=? AND head_sha=? AND batch=?
           AND kind != 'endpoints' ORDER BY id""",
        (repo_id, head_sha, latest["batch"])).fetchall()


def head_status(conn: sqlite3.Connection, repo_id: int, head_sha: str) -> str:
    return batch_status(newest_batch(conn, repo_id, head_sha))


def endpoints_status(conn: sqlite3.Connection, repo_id: int, head_sha: str) -> str:
    """The newest endpoint verdict on this head: passed, failed, or 'none'."""
    if not head_sha:
        return "none"
    row = conn.execute(
        """SELECT status FROM checks WHERE repo_id=? AND head_sha=? AND kind='endpoints'
           ORDER BY id DESC LIMIT 1""", (repo_id, head_sha)).fetchone()
    return row["status"] if row is not None else "none"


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
        "endpoints": endpoints_status(conn, repo["id"], head),
    }
