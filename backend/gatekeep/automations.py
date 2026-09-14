"""Automations — a standing instruction to the worker, fired on a schedule.

"Send me a progress report of project_x every morning" is a card nobody wants
to type out by hand every day. An automation is that card, saved: a name, a
task, a repository, a stage to send it to, and a time of day. A background
thread fires it the same way a person pressing Dispatch would — through
`pipeline.dispatch_stage`, the one path a run opens from a board — so
everything downstream is a card like any other: it queues for the worker, it
can be reviewed, it can become a pull.

Firing is not a second door around the worker switch. It only ever queues a
run; a disabled worker leaves that run sitting in `ready` exactly as it would
a card a person dispatched by hand.

Sharing one under Community Tools carries the recipe only — name, task, stage,
run time — never the repository, which is the author's own and usually
private. `close_automation` is what an adopted copy goes through, the same
closed-on-arrival stance `roles.close_role` takes (rule 16): it cannot fire
until the new owner has picked a repository of their own and turned it on.
"""
from __future__ import annotations

import calendar
import re
import sqlite3
import threading
import time
from typing import Any

from . import community, config
from .auth import Actor
from .db import cursor, now, retry_on_conflict

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# What an automation can be sent to. Never 'review' — that hop is gatekeep's
# own, made once per implement run, and not something a schedule may trigger
# on its own (rule 22).
STAGES = ("spec", "implement")

# Every column an automation's recipe owns, shared between create and adopt so
# both build the same INSERT.
COLUMNS = ("repo_id", "name", "task", "stage", "run_time", "enabled", "published",
           "topics", "origin_id", "last_run_at", "next_run_at")


def validate_time(value: str) -> str:
    if not TIME_RE.match(value):
        raise ValueError("run_time must be HH:MM, 24-hour, UTC")
    return value


def validate_stage(value: str) -> str:
    if value not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}")
    return value


def compute_next(run_time: str, after: str | None = None) -> str:
    """The next UTC timestamp `run_time` (HH:MM) falls on, strictly after `after`
    (default now). Today if that time has not happened yet, tomorrow if it has."""
    hh, mm = (int(p) for p in run_time.split(":"))
    base = time.strptime(after or now(), "%Y-%m-%dT%H:%M:%SZ")
    candidate = calendar.timegm((base.tm_year, base.tm_mon, base.tm_mday, hh, mm, 0, 0, 0, 0))
    if candidate <= calendar.timegm(base):
        candidate += 86400
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(candidate))


def automation_json(row: sqlite3.Row, *, mine: bool = True,
                    catalog: bool = False) -> dict[str, Any]:
    data = dict(row)
    data.pop("owner_id", None)
    data["enabled"] = bool(row["enabled"])
    data["published"] = bool(row["published"])
    data["topics"] = community.split_topics(row["topics"])
    data["mine"] = mine
    if catalog:
        # The recipe is the listing; the repository it fires into, whether it
        # is on, and when it last or next runs are the owner's own business,
        # not something a stranger browsing the catalog needs to see.
        for key in ("repo_id", "repo_name", "enabled", "last_run_at", "next_run_at"):
            data.pop(key, None)
    return data


def close_automation(automation: dict[str, Any]) -> dict[str, Any]:
    """Shut an automation adopted from Community Tools as far as it will go.

    It lands pointed at nothing: the target repository is the new owner's
    choice, never carried across — the author's repo is usually private and
    is not this account's to fire into. It cannot run until they have picked
    one of their own and turned it on, the same reasoning `roles.close_role`
    documents: firing on its own is authority, and authority needs a human to
    grant it.
    """
    automation["repo_id"] = None
    automation["enabled"] = 0
    automation["published"] = 0
    automation["last_run_at"] = None
    automation["next_run_at"] = None
    return automation


def adopt(conn: sqlite3.Connection, owner_id: int, src: sqlite3.Row) -> int:
    """Copy a published automation into another account's library. Returns the
    new id. A copy, not a link — see `close_automation`."""
    row = close_automation({c: src[c] for c in COLUMNS})
    row["origin_id"] = src["id"]
    cols = ", ".join(("owner_id", *COLUMNS, "created_at", "updated_at"))
    marks = ", ".join("?" * (len(COLUMNS) + 3))
    cur = conn.execute(
        f"INSERT INTO automations ({cols}) VALUES ({marks})",
        (owner_id, *(row[c] for c in COLUMNS), now(), now()))
    return int(cur.lastrowid)


def automation_actor(automation: sqlite3.Row) -> Actor:
    """Who opens a run nobody clicked, this time.

    Not the account that owns it: nobody is at the keyboard when a schedule
    fires. Not a person's name either, for the same reason `pipeline.system_actor`
    is not — the authority is real but was granted earlier, when a human set
    this schedule up through a `require_human` endpoint. What keeps it bounded
    is the same thing that bounds that hop: firing only ever queues a run, and
    the run still executes as this account's own agents, under their own
    budgets and role.
    """
    return Actor(kind="system", id=automation["id"],
                name=f"automation:{automation['name']}", user_id=automation["owner_id"])


@retry_on_conflict
def fire(conn: sqlite3.Connection, automation: sqlite3.Row) -> None:
    """File the automation's task as an issue, put it on the board, and send it
    to its stage — the same three things a person does by hand. Reschedules
    itself for its next occurrence either way."""
    from . import pipeline

    ts = now()
    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r JOIN users u ON u.id = r.owner_id
           WHERE r.id=?""", (automation["repo_id"],)).fetchone()
    if repo is None:
        # The repository is gone. Nothing to fire into, and nothing a retry
        # tomorrow would fix.
        conn.execute("UPDATE automations SET enabled=0, updated_at=? WHERE id=?",
                     (ts, automation["id"]))
        return

    actor = automation_actor(automation)
    board = pipeline.ensure_board(conn, repo["id"])
    issue, _ = pipeline.file_issue(conn, repo, actor, automation["name"],
                                   automation["task"], on_board=True)
    card = conn.execute(
        "SELECT * FROM cards WHERE issue_id=? ORDER BY id DESC LIMIT 1",
        (issue["id"],)).fetchone()
    try:
        pipeline.dispatch_stage(conn, repo, board, card, automation["stage"], actor)
    except (ValueError, pipeline.BudgetExceeded) as exc:
        pipeline.comment_issue(conn, repo["id"], issue["id"], actor,
                               f"This automation could not start a run: {exc}")
    conn.execute(
        "UPDATE automations SET last_run_at=?, next_run_at=?, updated_at=? WHERE id=?",
        (ts, compute_next(automation["run_time"], ts), ts, automation["id"]))


def due(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM automations WHERE enabled=1 AND repo_id IS NOT NULL
           AND next_run_at IS NOT NULL AND next_run_at <= ? ORDER BY next_run_at LIMIT 20""",
        (now(),)).fetchall()


def sweep() -> int:
    """Fire whatever is due. Returns how many actually fired. One bad
    automation is logged and skipped, the same stance `notify.poll_once` takes
    with one bad update — it must not stop the rest of the batch."""
    with cursor() as conn:
        rows = due(conn)
    fired = 0
    for row in rows:
        try:
            with cursor() as conn:
                fresh = conn.execute("SELECT * FROM automations WHERE id=?",
                                     (row["id"],)).fetchone()
                if (fresh is None or not fresh["enabled"] or not fresh["repo_id"]
                        or (fresh["next_run_at"] or "") > now()):
                    continue          # edited, disabled, or already handled since
                fire(conn, fresh)
                fired += 1
        except Exception as exc:      # noqa: BLE001 - keep the sweep alive
            print(f"[gatekeep] automations: could not fire #{row['id']}: {exc}")
    return fired


class Scheduler:
    """One daemon thread that fires whatever is due. Always runs, the same
    stance `preview.Reaper` takes; `GATEKEEP_AUTOMATIONS=0` makes every tick a
    no-op rather than stopping the thread, so turning it back on needs no
    restart."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._loop, name="gatekeep-automations",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if config.AUTOMATIONS_ENABLED:
                try:
                    sweep()
                except Exception as exc:  # noqa: BLE001 - keep the loop alive
                    print(f"[gatekeep] automations: {exc}")
            self._stop.wait(config.AUTOMATIONS_POLL_SECONDS)
