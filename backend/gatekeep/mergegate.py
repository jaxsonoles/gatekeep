"""The merge gate: gatekeep deciding whether a person is needed.

`decide` composes three things that are kept apart on purpose, risk
(`risk.py`), readiness (`pipeline.readiness`) and the opt-ins, into one of
three words with reasons:

    merge   risk is low, every readiness boolean is true, every path in the
            diff is one the policy lets the gate land, the instance is live
            and the repository has auto merge on
    human   the evidence is in and green, and the risk says a person merges
    hold    something is missing, stale, failed or unclassified, or the gate
            is not live: nothing to do but wait

Missing or truncated evidence is a hold, never a guess. A decision is a row
in `merge_decisions`, one per evaluation that changed anything, bound to the
head and base it was made on; the audit trail is that table plus the audit
row a merge writes. The mode is an instance setting, `dry_run` until an
admin touches it; in dry run the gate only ever writes rows.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, NamedTuple

from . import config, gitcmd, notify, pipeline, risk
from .auth import audit
from .db import cursor, now, set_setting, setting

MODES = ("dry_run", "live")
SETTING_MODE = "merge_gate.mode"
DECISIONS = ("merge", "hold", "human")
READINESS_KEYS = ("check_passed", "no_blocking_findings", "up_to_date", "mergeable",
                  "approved")


class Decision(NamedTuple):
    decision: str
    reasons: list[str]
    mode: str
    head_sha: str
    base_sha: str
    risk_level: str
    policy_version: str
    readiness: dict[str, bool]


def mode(conn: sqlite3.Connection | None = None) -> str:
    """The instance mode. Read on every evaluation, so a flip takes effect
    at the next sweep and needs no restart. There is no environment variable
    that turns it live (rule 33)."""
    if conn is None:
        with cursor() as c:
            return mode(c)
    value = setting(conn, SETTING_MODE)
    return value if value in MODES else "dry_run"


def set_mode(conn: sqlite3.Connection, actor, value: str) -> None:
    """Admin plus PIN, at the router. Live is the one setting on this server
    that lets gatekeep move a default branch by itself, and even then only
    on a repository whose owner turned auto merge on."""
    if value not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    set_setting(conn, SETTING_MODE, value)
    audit(conn, actor, "server.merge_gate", detail=value)


def _paths_fit(git_dir, base: str, head: str, policy: risk.Policy) -> tuple[bool, str]:
    """Whether every path in the diff is one the policy lets the gate land."""
    try:
        changed = gitcmd.changes(git_dir, base, head)
    except gitcmd.GitError as exc:
        return False, f"the diff could not be read: {exc}"
    outside = [c["path"] for c in changed if not risk._matches(c["path"], policy.auto_merge)]
    if outside:
        return False, (f"{outside[0]} is outside the auto-merge globs"
                       + (f" (+{len(outside) - 1} more)" if len(outside) > 1 else ""))
    return True, ""


def decide(conn: sqlite3.Connection, repo: sqlite3.Row, pull: sqlite3.Row,
           *, mode_now: str | None = None) -> Decision:
    """The gate's answer for this pull's refs as they are right now."""
    mode_now = mode_now or mode(conn)
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    ready = pipeline.readiness(conn, repo, pull)
    booleans = {k: bool(ready.get(k)) for k in READINESS_KEYS}
    head, base = ready["head_sha"], ready["base_sha"]
    risk_row = risk.decide(conn, repo, pull, git_dir)
    level = risk_row["level"] if risk_row is not None else "unclassified"
    version = risk_row["policy_version"] if risk_row is not None else ""

    def out(decision: str, reasons: list[str]) -> Decision:
        return Decision(decision, reasons, mode_now, head, base, level, version, booleans)

    if not head or not base:
        return out("hold", ["the branches could not be resolved"])
    if not ready["ready"]:
        return out("hold", list(ready["reasons"]))
    if level == "unclassified":
        why = json.loads(risk_row["reasons"] or "[]") if risk_row is not None else []
        return out("hold", ["risk is unclassified"] + why[:2])
    if level != "low":
        return out("human", [f"risk is {level}: a person merges this"])
    policy = risk.load_policy(git_dir, base)
    fits, why = _paths_fit(git_dir, base, head, policy)
    if not fits:
        return out("human", [why])
    if not pipeline._get(repo, "auto_merge"):
        return out("hold", ["auto merge is off for this repository"])
    if mode_now != "live":
        return out("hold", ["the gate is in dry run: this would have merged"])
    return out("merge", ["low risk, every readiness check true, auto merge on, gate live"])


def newest(conn: sqlite3.Connection, pull_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM merge_decisions WHERE pull_id=? ORDER BY id DESC LIMIT 1",
        (pull_id,)).fetchone()


def _same(row: sqlite3.Row | None, d: Decision) -> bool:
    if row is None:
        return False
    return (row["head_sha"] == d.head_sha and row["base_sha"] == d.base_sha
            and row["mode"] == d.mode and row["decision"] == d.decision
            and row["risk_level"] == d.risk_level
            and json.loads(row["readiness"] or "{}") == d.readiness
            and json.loads(row["reasons"] or "[]") == d.reasons)


def record(conn: sqlite3.Connection, repo_id: int, pull_id: int,
           d: Decision) -> sqlite3.Row:
    cur = conn.execute(
        """INSERT INTO merge_decisions (repo_id, pull_id, head_sha, base_sha, mode,
                                        risk_level, policy_version, readiness,
                                        decision, reasons, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (repo_id, pull_id, d.head_sha, d.base_sha, d.mode, d.risk_level,
         d.policy_version, json.dumps(d.readiness), d.decision, json.dumps(d.reasons),
         now()))
    return conn.execute("SELECT * FROM merge_decisions WHERE id=?",
                        (cur.lastrowid,)).fetchone()


def evaluate(conn: sqlite3.Connection, repo: sqlite3.Row,
             pull: sqlite3.Row) -> sqlite3.Row:
    """Decide, and keep the decision when it differs from the newest one.
    An evaluation that repeats the last row exactly writes nothing, so a
    sweep every half minute leaves one row per change of mind, not one
    per tick."""
    d = decide(conn, repo, pull)
    last = newest(conn, pull["id"])
    if _same(last, d):
        return last
    return record(conn, repo["id"], pull["id"], d)


def to_json(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"id": row["id"], "decision": row["decision"], "mode": row["mode"],
            "head_sha": row["head_sha"], "base_sha": row["base_sha"],
            "risk_level": row["risk_level"], "policy_version": row["policy_version"],
            "readiness": json.loads(row["readiness"] or "{}"),
            "reasons": json.loads(row["reasons"] or "[]"),
            "merge_sha": row["merge_sha"], "created_at": row["created_at"],
            "pull_id": row["pull_id"], "repo_id": row["repo_id"]}


def _open_pulls(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT p.*, r.owner_id, u.username AS owner_name, r.name AS repo_name
           FROM pulls p JOIN repos r ON r.id = p.repo_id JOIN users u ON u.id = r.owner_id
           WHERE p.state='open' ORDER BY p.id""").fetchall()


def _repo_row(conn: sqlite3.Connection, repo_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo_id,)).fetchone()


def _merge(conn: sqlite3.Connection, repo: sqlite3.Row, pull: sqlite3.Row,
           decision: sqlite3.Row) -> str | None:
    """Land one pull under a `merge` decision, live. The refs are named:
    `merge_branch` refuses if either moved since the decision, and the base
    is compared-and-swapped once more inside git. Never a rebase or a
    squash, which rewrite the SHAs the decision named. Returns the merge
    sha, or None with a hold row written saying why."""
    actor = pipeline.system_actor(repo["owner_id"])
    text = (f"Merge pull request #{pull['number']} from {pull['head_branch']}\n\n"
            f"{pull['title']}\n\nMerged by the gate under decision #{decision['id']}.\n")
    try:
        sha = pipeline.merge_pull_row(
            conn, repo, actor, pull, "merge", text,
            note=f" under gate decision #{decision['id']}",
            expect_head=decision["head_sha"], expect_base=decision["base_sha"],
            action="pull.auto_merge")
    except gitcmd.GitError as exc:
        # A moved ref or a conflict that appeared since: a hold, with the
        # reason, and the next sweep decides again from fresh refs.
        held = Decision("hold", [f"could not merge: {exc}"], decision["mode"],
                        decision["head_sha"], decision["base_sha"],
                        decision["risk_level"], decision["policy_version"],
                        json.loads(decision["readiness"] or "{}"))
        record(conn, repo["id"], pull["id"], held)
        return None
    conn.execute("UPDATE merge_decisions SET merge_sha=? WHERE id=?", (sha, decision["id"]))
    notify.emit_merge(conn, repo, pull, decision, sha)
    return sha


def sweep() -> int:
    """Re-evaluate every open pull. Returns how many decisions were written.
    Runs in the automations tick; in dry run it only ever writes rows. Live,
    a pull whose newest decision already said `merge` on this exact (head,
    base) and says so again from freshly resolved refs is merged, at most
    `MERGE_GATE_MAX` per sweep. Two sweeps agreeing is the recheck the plan
    asks for; the first `merge` is written down and waited on. One bad pull
    is logged and skipped, the stance every other sweep takes."""
    written = 0
    merged = 0
    with cursor() as conn:
        pulls = _open_pulls(conn)
    for pull in pulls:
        try:
            with cursor() as conn:
                repo = _repo_row(conn, pull["repo_id"])
                fresh = conn.execute("SELECT * FROM pulls WHERE id=? AND state='open'",
                                     (pull["id"],)).fetchone()
                if repo is None or fresh is None:
                    continue
                before = newest(conn, pull["id"])
                after = evaluate(conn, repo, fresh)
                if before is None or after["id"] != before["id"]:
                    written += 1
                    continue
                # Only a second `merge` on the same pair proceeds. `after` is
                # `before` here, so both the earlier row and the fresh
                # decision agree, live, on this head and base.
                if (after["decision"] == "merge" and after["mode"] == "live"
                        and mode(conn) == "live" and pipeline._get(repo, "auto_merge")
                        and merged < config.MERGE_GATE_MAX):
                    if _merge(conn, repo, fresh, after):
                        merged += 1
                    written += 1
        except Exception as exc:              # noqa: BLE001 - keep the sweep alive
            print(f"[gatekeep] merge gate: could not evaluate pull #{pull['number']}: {exc}")
    return written


def server_state(conn: sqlite3.Connection, limit: int = 30) -> dict[str, Any]:
    """What the Server page shows: the mode and the newest decisions."""
    rows = conn.execute(
        """SELECT d.*, p.number AS pull_number, p.title AS pull_title,
                  r.name AS repo_name, u.username AS repo_owner
           FROM merge_decisions d JOIN pulls p ON p.id = d.pull_id
           JOIN repos r ON r.id = d.repo_id JOIN users u ON u.id = r.owner_id
           ORDER BY d.id DESC LIMIT ?""", (limit,)).fetchall()
    out = []
    for r in rows:
        d = to_json(r)
        d.update({"pull_number": r["pull_number"], "pull_title": r["pull_title"],
                  "repo": f"{r['repo_owner']}/{r['repo_name']}"})
        out.append(d)
    return {"mode": mode(conn), "max_per_sweep": config.MERGE_GATE_MAX,
            "decisions": out}
