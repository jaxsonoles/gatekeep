"""Runs approved agent runs against a disposable git worktree.

The loop is deliberately small and boring:

    queued run -> claim it -> build a worktree off the bare repo
               -> drive the coding-agent CLI inside that worktree
               -> commit whatever it changed onto the run's branch
               -> run the repo's own check against it
               -> hand the card on by its stage if it passed, tear the worktree down

Three rules shape everything here:

* **The worktree is the blast radius.** The agent's cwd is a throwaway checkout
  under ``data/work/``. It never sees the bare repo, the database, or any other
  project on the machine. Commits land on the run's own branch, never on a
  default branch, and nothing is ever force-pushed.
* **Subscription auth only, never an API key.** The CLI is invoked with
  ``ANTHROPIC_API_KEY`` and friends stripped from the environment, so it uses
  the logged-in subscription and a stray exported key cannot start billing.
  The verify command gets the same stripped environment.
* **Finishing the agent is not finishing the run.** A card only moves on
  if the repo's own ``verify_cmd`` passed against the commit. Exit code zero
  from the CLI means the agent stopped, not that the code works.
* **Where a card goes next is decided by its stage, not by its column.** A spec
  posts to the issue and returns to Backlog; an implement hands on to the
  reviewer, or opens a pull when there is none; a review opens the pull only
  on an explicit approve. Anything that did not succeed goes back to Backlog
  for a person — unless the repository's loop is on, in which case a failed
  stage runs again and a rejected review goes back to the implementer, a
  capped number of times. See ``advance_card`` and ``hand_back``.
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from . import (apps, checks, claudecode, config, gitcmd, homecopy, hostaccount,
               mergegate, notify, pipeline, prompts, relay, roles, transcript)
from .auth import Actor, audit
from .db import cursor, now, set_setting, setting
from .hostaccount import AccountError, HostAccount

TERMINAL = ("succeeded", "failed", "denied", "cancelled")

# The switch under Server. Once an admin has touched it, it wins; until then
# GATEKEEP_WORKER decides, so a fresh install still boots with the worker off.
SETTING_ENABLED = "worker.enabled"


def enabled(conn: sqlite3.Connection | None = None) -> bool:
    """Whether a queued run gets executed. Read on every poll, so a flip in the
    app takes effect within one poll interval and needs no restart."""
    if conn is None:
        with cursor() as c:
            return enabled(c)
    value = setting(conn, SETTING_ENABLED)
    if value == "":
        return config.WORKER_ENABLED
    return value == "1"


def set_enabled(conn: sqlite3.Connection, actor: Actor, on: bool) -> None:
    set_setting(conn, SETTING_ENABLED, "1" if on else "0")
    audit(conn, actor, "server.worker", detail="on" if on else "off")


def state(conn: sqlite3.Connection) -> dict[str, Any]:
    """What the Server page shows. Turning the worker off never interrupts a
    run: the one in flight finishes, and the queue simply waits."""
    value = setting(conn, SETTING_ENABLED)
    running = [r["id"] for r in conn.execute(
        "SELECT id FROM agent_runs WHERE status='running' ORDER BY id").fetchall()]
    queued = conn.execute(
        "SELECT COUNT(*) AS n FROM agent_runs WHERE status='queued'").fetchone()["n"]
    return {
        "enabled": enabled(conn),
        "source": "setting" if value else "env",
        "env_default": config.WORKER_ENABLED,
        "running_run_id": running[0] if running else None,
        "running_run_ids": running,
        "slots": config.WORKER_SLOTS,
        "repo_slots": config.REPO_SLOTS,
        "queued": queued,
        # 'on' only when a run would actually get one: the setting and a
        # working bwrap. 'refusing' is the setting without the binary.
        "sandbox": ("on" if sandbox_usable() else "refusing") if config.RUN_SANDBOX else "off",
        # Check batches queued by a push, run with no CLI; they take a slot
        # like a run does.
        "queued_checks": checks.queued_count(conn),
    }

# Stripped before the CLI starts: these would switch it off subscription auth.
BANNED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


def log_event(run_id: int | None, kind: str, message: str) -> None:
    """One line in the run's log. None is a queued check batch, which has no
    run to log to; its rows carry their own output."""
    if run_id is None:
        return
    with cursor() as conn:
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), kind, message[:8000]))


SENTENCE = 120       # the longest a cause or a fix may be, so a phone shows it whole


def _sentence(text: str) -> str:
    text = " ".join((text or "").split()).rstrip(".")
    if len(text) > SENTENCE:
        text = text[:SENTENCE - 1].rstrip() + "…"
    return text + "."


# What the CLI says when the account, not the agent, is what stopped. Matched
# against the CLI's own last words, lowercased. Kept to phrases that can only
# mean the subscription could not answer: a run whose *task* is about rate
# limits must not be read as one that hit them, so nothing here is a word the
# work itself would use.
_BLOCKED_PHRASES = (
    "session limit",
    "usage limit",
    "rate limit reached",
    "credit balance is too low",
    "please run /login",
    "invalid api key",
    "authentication_error",
    "oauth token has expired",
)


# A limit notice is the CLI's whole last word, not a sentence inside a report.
# The length test is what keeps a card *about* rate limiting from being read as
# a run that hit one: an agent that did the work writes far more than this.
_BLOCKED_MAX_CHARS = 200


def blocked_by_account(summary: str) -> bool:
    """Whether a run stopped because the account could not answer.

    The difference matters to rule 22: running the card again cannot change
    this, so it is never retried. A pass spent on it is a pass the card does
    not get when the quota comes back, which is exactly how a session limit
    parked two cards in Backlog with no work done.
    """
    text = (summary or "").strip()
    if not text or len(text) > _BLOCKED_MAX_CHARS:
        return False
    lowered = text.lower()
    return any(phrase in lowered for phrase in _BLOCKED_PHRASES)


def diagnose(exit_code: int | None, verify_status: str = "",
             verify_exit_code: int | None = None,
             stats: dict[str, Any] | None = None,
             budget: float | None = None,
             summary: str = "") -> tuple[str, str]:
    """Why a run failed and what to try, one sentence each.

    From what the worker recorded — the CLI's own stop reason, its exit code,
    the check's verdict — and never from the agent's prose, so the sentences
    can go to a phone. The order matches `notify._outcome`: the check's
    verdict beats the CLI's exit, because a run whose code failed its check
    did finish. Never returns a half-empty pair.
    """
    stats = stats or {}
    if verify_status == "failed":
        return (_sentence(f"The repository's check failed with exit {verify_exit_code}"),
                _sentence("Read the check output on the run; the work is still on the branch"))
    if verify_status == "timeout":
        return (_sentence(f"The repository's check did not finish within "
                          f"{config.VERIFY_TIMEOUT_SECONDS}s"),
                _sentence("Make the verify command faster or raise GATEKEEP_VERIFY_TIMEOUT"))
    subtype = stats.get("subtype") or ""
    if subtype == "error_max_budget_usd":
        cap = f"${budget:.2f}" if isinstance(budget, (int, float)) else ""
        return (_sentence(f"The agent hit its {cap} budget before it finished"),
                _sentence("Raise the role's budget or narrow the card; the branch is kept"))
    if subtype == "error_max_turns" or exit_code == EXIT_TURNS:
        return (_sentence("The agent hit its turn budget before it finished"),
                _sentence("Raise the role's turn budget or split the card"))
    if exit_code == EXIT_STALLED:
        return (_sentence(f"The agent printed nothing for {stall_seconds()}s, so it was stopped"),
                _sentence("Read the last command in the log; it likely waited on something "
                          "that never finished"))
    if exit_code == EXIT_TIMEOUT:
        return (_sentence("The agent ran out of time before it finished"),
                _sentence("Raise the role's time limit or split the card; the branch is kept"))
    if verify_status == "error":
        return (_sentence("The repository's check could not be started"),
                _sentence("Fix the verify command under Agents, then run again"))
    # Before the generic exit-code sentence: "exit 1" is true of a session
    # limit and tells a person nothing they can act on.
    if blocked_by_account(summary):
        return (_sentence("Claude Code could not run this: "
                          + (summary or "").strip().splitlines()[0]),
                _sentence("Wait for the limit to reset or sign in again under "
                          "Account, then send the card on"))
    if exit_code is None:
        return (_sentence("The agent could not be started"),
                _sentence("Check Claude Code under Account and the server log, then run again"))
    return (_sentence(f"The agent exited with code {exit_code} before it finished"),
            _sentence("Open the run log for the last error, then run again"))


def _finish(run_id: int, status: str, summary: str, exit_code: int | None,
            verify_status: str = "", verify_exit_code: int | None = None,
            stats: dict[str, Any] | None = None, *, cause: str = "",
            fix: str = "", tell: bool = True) -> None:
    """Close a run. `exit_code` stays the CLI's; verify reports separately.

    Unreported stats stay NULL rather than becoming zero: "this run did not say
    what it cost" and "this run cost nothing" are different facts, and a report
    that conflates them understates the bill.

    A failure gets a cause and a fix: `diagnose` composes them from what was
    recorded, unless the caller knows better (a setup that never ran the
    agent, a worktree that could not be made). `tell=False` is for a caller
    that will say where the card went in the same message, after it knows.
    """
    stats = stats or {}
    if status == "failed" and not (cause and fix):
        budget = None
        with cursor() as conn:
            policy = roles.policy_for_run(conn.execute(
                "SELECT run_policy, '' AS agent_model FROM agent_runs WHERE id=?",
                (run_id,)).fetchone())
            budget = policy.get("max_budget_usd")
        cause, fix = diagnose(exit_code, verify_status, verify_exit_code, stats,
                              budget, summary)
    if status != "failed":
        cause = fix = ""
    with cursor() as conn:
        # The relay's token dies with the run, and a question nobody answered
        # is closed as denied so no button on the page outlives it.
        prompts.expire(conn, run_id, why="the run ended")
        conn.execute("UPDATE agent_runs SET relay_token='' WHERE id=?", (run_id,))
        conn.execute(
            """UPDATE agent_runs SET status=?, summary=?, exit_code=?, finished_at=?,
                      verify_status=?, verify_exit_code=?, cost_usd=?, num_turns=?,
                      input_tokens=?, output_tokens=?, duration_ms=?,
                      cache_read_tokens=?, cache_write_tokens=?,
                      fail_reason=?, fail_fix=?
               WHERE id=?""",
            (status, summary[:20000], exit_code, now(),
             verify_status, verify_exit_code,
             stats.get("cost_usd"), stats.get("num_turns"),
             stats.get("input_tokens"), stats.get("output_tokens"),
             stats.get("duration_ms"), stats.get("cache_read_tokens"),
             stats.get("cache_write_tokens"), cause, fix, run_id))
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), "status", f"run {status}"))
        if cause:
            conn.execute(
                "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
                (run_id, now(), "error", f"{cause} {fix}"))
        # A failure is told here, whatever path led to it. A success with a card
        # is told by advance_card, which knows whether a person is next or
        # another stage is; one without a card has nobody else to tell.
        if status == "failed" and tell:
            notify.emit(conn, "failed", run_id)
        elif status == "succeeded":
            card = conn.execute("SELECT card_id FROM agent_runs WHERE id=?",
                                (run_id,)).fetchone()
            if card is not None and not card["card_id"]:
                notify.emit(conn, "review", run_id)


def claim_next() -> sqlite3.Row | None:
    """Atomically take one queued run. The WHERE clause is the lock.

    Highest priority first, then oldest. A run is skipped when its
    repository already has `REPO_SLOTS` runs going, or when a running run
    already holds the same branch or the same card: those are the two
    things that actually race (a second `git worktree add -B <branch>`, or
    two runs landing the same card). A shared repository alone is fine —
    each run gets its own worktree and branch.
    """
    with cursor() as conn:
        row = conn.execute(
            """SELECT r.*, a.name AS agent_name, a.model AS agent_model
               FROM agent_runs r JOIN agents a ON a.id = r.agent_id
               WHERE r.status = 'queued'
                 AND (r.repo_id IS NULL OR (SELECT COUNT(*) FROM agent_runs
                      WHERE status = 'running' AND repo_id = r.repo_id) < ?)
                 AND NOT EXISTS
                     (SELECT 1 FROM agent_runs g
                      WHERE g.status = 'running'
                        AND ((r.branch <> '' AND g.repo_id = r.repo_id
                              AND g.branch = r.branch)
                             OR (r.card_id IS NOT NULL AND g.card_id = r.card_id)))
               ORDER BY r.priority DESC, r.id LIMIT 1""",
            (config.REPO_SLOTS,)).fetchone()
        if row is None:
            return None
        changed = conn.execute(
            """UPDATE agent_runs SET status='running', started_at=COALESCE(started_at,?)
               WHERE id=? AND status='queued'""", (now(), row["id"])).rowcount
        if not changed:
            return None          # someone else got there first
        # Claiming is what makes "in progress" true, so this is where the card
        # moves there — not dispatch, which only queues.
        if row["card_id"]:
            pipeline.land(conn, row["card_id"], "doing")
        return row


# --------------------------------------------------------------------------- #
# stream parsing
# --------------------------------------------------------------------------- #

def summarize_line(raw: str) -> tuple[str, str] | None:
    """Turn one stream-json line into a (kind, message) run event.

    Unrecognised shapes are dropped rather than dumped raw — the run log is
    meant to be readable in the UI, and the full CLI output is not interesting
    once it has been reduced to 'what did it actually do'.
    """
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(ev, dict):
        return None

    etype = ev.get("type")
    if etype == "system":
        if ev.get("subtype") == "init":
            tools = ev.get("tools") or []
            return ("system", f"session started — {len(tools)} tools available")
        return None

    if etype == "assistant":
        parts = (ev.get("message") or {}).get("content") or []
        texts, tools = [], []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and part.get("text", "").strip():
                texts.append(part["text"].strip())
            elif part.get("type") == "tool_use":
                target = ""
                inp = part.get("input") or {}
                for key in ("file_path", "path", "command", "pattern"):
                    if isinstance(inp.get(key), str):
                        target = inp[key]
                        break
                tools.append(f"{part.get('name', 'tool')}({target[:120]})")
        if tools:
            return ("tool", " ".join(tools))
        if texts:
            return ("message", "\n".join(texts))
        return None

    if etype == "result":
        cost = ev.get("total_cost_usd")
        turns = ev.get("num_turns")
        bits = [b for b in (f"{turns} turns" if turns else "",
                            f"${cost:.4f}" if isinstance(cost, (int, float)) else "")
                if b]
        return ("result", "finished" + (f" — {', '.join(bits)}" if bits else ""))

    return None


def result_stats(raw: str) -> dict[str, Any] | None:
    """What the run cost, off the terminal result event.

    The CLI reports far more than the old log line kept: turns, wall clock, and
    the token split including cache reads, which is where most of a long run's
    input actually goes.
    """
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(ev, dict) or ev.get("type") != "result":
        return None
    usage = ev.get("usage") or {}
    inp = sum(v for k, v in usage.items()
              if k in ("input_tokens", "cache_read_input_tokens",
                       "cache_creation_input_tokens") and isinstance(v, int))
    out = usage.get("output_tokens")
    read = usage.get("cache_read_input_tokens")
    wrote = usage.get("cache_creation_input_tokens")
    subtype = ev.get("subtype")
    return {
        "cost_usd": ev.get("total_cost_usd"),
        "num_turns": ev.get("num_turns"),
        "duration_ms": ev.get("duration_ms"),
        "input_tokens": inp or None,
        "output_tokens": out if isinstance(out, int) else None,
        "cache_read_tokens": read if isinstance(read, int) else None,
        "cache_write_tokens": wrote if isinstance(wrote, int) else None,
        # How the CLI itself says it stopped: 'success', or an error_* such as
        # error_max_budget_usd. The exit code alone says "1", which is the
        # difference between a run that was not worth reading and one that
        # only needed a bigger budget.
        "subtype": subtype if isinstance(subtype, str) else "",
    }


def is_turn(raw: str) -> bool:
    """One top-level assistant turn, for the worker's own turn budget.

    Counted here rather than left to the CLI's own --max-turns so the worker
    can stop the run the moment the budget is crossed and say why. It counts
    top-level turns only, which is the other reason every shipped role denies
    Task: a subagent's turns do not count against it.
    """
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return False
    # A subagent's forwarded turns carry the Task call that spawned them.
    # Subagent spend is still capped by the dollar budget, which the CLI
    # counts across both.
    return (isinstance(ev, dict) and ev.get("type") == "assistant"
            and not ev.get("parent_tool_use_id")
            and bool((ev.get("message") or {}).get("content")))


def final_text(raw: str) -> str | None:
    """The CLI's own summary line, used as the run summary."""
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if isinstance(ev, dict) and ev.get("type") == "result":
        text = ev.get("result")
        text = text.strip() if isinstance(text, str) else ""
        # With a role's --json-schema the answer is the object, and the prose
        # may be empty. Kept in the summary, where whoever reads the run looks.
        shaped = ev.get("structured_output")
        if shaped is not None:
            block = "```json\n" + json.dumps(shaped, indent=2) + "\n```"
            text = f"{text}\n\n{block}" if text else block
        return text or None
    return None


def assistant_text(raw: str) -> str | None:
    """The prose of one assistant turn, or None when it said nothing.

    Kept as the run's answer of last resort. When the CLI stops for a reason
    of its own — a budget it was given, a limit on the plan — it emits a
    result event carrying no `result` string, and the agent's actual last
    words are left in the stream. A review that wrote its whole verdict and
    then hit its budget used to be recorded as 'agent exited with code 1',
    and the next implement pass read that instead of the findings.
    """
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(ev, dict) or ev.get("type") != "assistant":
        return None
    parts = [b.get("text", "") for b in (ev.get("message") or {}).get("content") or []
             if isinstance(b, dict) and b.get("type") == "text"]
    text = "\n".join(p for p in parts if p).strip()
    return text or None


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #

def git_identity() -> dict[str, str]:
    return {"GIT_AUTHOR_NAME": config.AGENT_GIT_NAME,
            "GIT_AUTHOR_EMAIL": config.AGENT_GIT_EMAIL,
            "GIT_COMMITTER_NAME": config.AGENT_GIT_NAME,
            "GIT_COMMITTER_EMAIL": config.AGENT_GIT_EMAIL}


def cli_limits() -> dict[str, str]:
    """The CLI's own shell limits: no background shells, and a cap on one
    command, so a run cannot spend its clock polling a suite it started."""
    ms = str(config.RUN_BASH_SECONDS * 1000)
    return {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
            "BASH_DEFAULT_TIMEOUT_MS": ms,
            "BASH_MAX_TIMEOUT_MS": ms}


def stall_seconds() -> int:
    return max(config.RUN_STALL_SECONDS, config.PROMPT_SECONDS + 60)


def agent_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in BANNED_ENV}
    # Where Anthropic's installer puts the CLI. A service manager's PATH rarely
    # has it, and "installed" on the account page should mean runs can find it.
    local_bin = os.path.expanduser("~/.local/bin")
    path = env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    if local_bin not in path.split(":"):
        env["PATH"] = f"{path}:{local_bin}"
    env.update(git_identity())
    env.update(cli_limits())
    return env


def check_env() -> dict[str, str]:
    """The environment for the repository's own setup and verify commands:
    the agent's, minus its git identity.

    That identity is an environment variable, and one of those beats any
    ``-c user.name`` a test suite sets on the commits it makes, so a suite
    that checks who authored a commit fails under the worker and nowhere
    else. The commit gatekeep itself makes names its author explicitly.
    """
    env = agent_env()
    for name in git_identity():
        env.pop(name, None)
    return env


def run_account(run: sqlite3.Row) -> HostAccount | None:
    """The server account whose Claude Code this run spends: its agent's owner.

    None under password auth, where every run uses gatekeep's own login as it
    always has. Under system auth an owner with no server account has no login
    to spend, and that is an error rather than a fall back to gatekeep's.
    """
    if not config.system_auth():
        return None
    with cursor() as conn:
        row = conn.execute(
            """SELECT u.username, u.os_user FROM agents a
               JOIN users u ON u.id = a.owner_id WHERE a.id = ?""",
            (run["agent_id"],)).fetchone()
    account = hostaccount.lookup(row["os_user"]) if row and row["os_user"] else None
    if account is None:
        owner = row["username"] if row else "its owner"
        raise AccountError(f"{owner} is not linked to an account on this server, "
                           f"so there is no Claude Code login to run this with")
    return account


def relay_config(run_id: int, token: str, port: int | None = None) -> str:
    """The one MCP server a run gets: gatekeep's own relay, as source on the
    command line the way hostside travels, under the system interpreter so
    another account can run it. The URL is loopback, which is the only
    address gatekeep binds. `port` is the app an endpoints run may reach with
    the relay's second tool, `fetch`; without it the tool is not offered."""
    source = Path(relay.__file__).read_text(encoding="utf-8")
    env = {"GATEKEEP_RELAY_URL": f"http://{config.HOST}:{config.PORT}",
           "GATEKEEP_RELAY_RUN": str(run_id),
           "GATEKEEP_RELAY_TOKEN": token,
           "GATEKEEP_RELAY_WAIT": str(config.PROMPT_SECONDS)}
    if port:
        env["GATEKEEP_RELAY_PORT"] = str(port)
    return json.dumps({"mcpServers": {relay.SERVER_NAME: {
        "command": config.HOST_PYTHON, "args": ["-I", "-c", source], "env": env}}})


class BootFailed(Exception):
    """The head's app did not come up for the endpoint check. The message is
    what a person reads; `output` is what the app printed."""

    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        self.output = output


def boot_app(run_id: int, workdir: Path, repo: sqlite3.Row,
             account: HostAccount | None) -> tuple[subprocess.Popen, int, Path]:
    """Start the branch's app for an endpoints run the way a deploy would,
    minus everything a deploy has that a check must not: no secrets, a
    scratch data directory, loopback only. Returns (process, port, log).
    Raises BootFailed when the port never answers."""
    from . import preview

    command = (repo["preview_cmd"] or "").strip()
    with cursor() as conn:
        port = preview._allocate_port(conn)
    env = preview.preview_env(port)
    data_dir = config.WORK_DIR / f"run-{run_id}.data"
    shutil.rmtree(data_dir, ignore_errors=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    env["APP_DATA_DIR"] = str(data_dir)
    log_path = config.WORK_DIR / f"run-{run_id}.app.log"
    log_event(run_id, "system", f"starting the app on 127.0.0.1:{port} for the endpoint "
                                "check — no secrets, scratch data directory")
    try:
        log = log_path.open("wb", buffering=0)
    except OSError as exc:
        raise BootFailed(f"could not open a log for the app: {exc}") from exc
    try:
        if account is None:
            proc = subprocess.Popen(
                command, cwd=str(workdir), env=env, shell=True, stdout=log,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True)
        else:
            proc = hostaccount.popen(account, ["/bin/sh", "-c", command],
                                     cwd=str(workdir),
                                     timeout=config.RUN_TIMEOUT_SECONDS + 120,
                                     merge_stderr=True,
                                     extra_env={"PORT": str(port), "HOST": env["HOST"],
                                                "APP_DATA_DIR": str(data_dir)})
            threading.Thread(target=_pump, daemon=True,
                             args=(proc.stdout, lambda line: log.write(line.encode()))).start()
    except OSError as exc:
        log.close()
        raise BootFailed(f"could not start the app: {exc}") from exc
    deadline = time.monotonic() + config.PREVIEW_BOOT_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            printed = preview.tail_log({"log_path": str(log_path)}, 4000)
            raise BootFailed(f"the app exited with {proc.returncode} before it answered "
                             f"on port {port}", printed)
        if preview.accepting(port):
            log_event(run_id, "system", f"the app answers on port {port}")
            return proc, port, log_path
        time.sleep(0.25)
    _kill_group(proc)
    printed = preview.tail_log({"log_path": str(log_path)}, 4000)
    raise BootFailed(f"the app did not answer on port {port} within "
                     f"{config.PREVIEW_BOOT_SECONDS}s — check it binds $PORT on $HOST",
                     printed)


def stop_app(run_id: int, proc: subprocess.Popen | None, log_path: Path | None) -> None:
    if proc is not None and proc.poll() is None:
        _kill_group(proc)
    shutil.rmtree(config.WORK_DIR / f"run-{run_id}.data", ignore_errors=True)
    if log_path is not None:
        log_path.unlink(missing_ok=True)


def sandbox_argv(worktree: Path, git_dir: Path | None,
                 files: list[Path]) -> list[str]:
    """The bwrap invocation a same-account run executes under.

    On top of `preview.bwrap_base` (system toolchains read-only, fresh /proc,
    /dev and /tmp, nothing else from /), a run needs four more things and gets
    exactly those:

    * a home that is *this* account's path but empty, with `~/.claude` and
      `~/.claude.json` bound writable — the CLI's login and state — and the
      CLI itself readable wherever it is installed;
    * the run's own repository, when it has one: the bare repo read-only, so
      git inside the worktree can read history, and its `worktrees/<run>`
      entry writable, because git keeps the checkout's index and HEAD there;
    * the worktree, writable, at its own absolute path, as the cwd;
    * the files beside the worktree the CLI is started with (the role's
      instructions, the relay config), each read-only on its own.

    The network is the host's, as a preview's is: the CLI reaches Anthropic
    and the relay reaches gatekeep over loopback. What is missing is the
    point — the rest of the home, the repo store, the database, other runs.
    """
    from . import preview  # preview imports BANNED_ENV from here; not at the top

    home = os.environ.get("HOME") or str(Path.home())
    argv = preview.bwrap_base() + [
        "--tmpfs", home, "--setenv", "HOME", home,
        "--bind-try", f"{home}/.claude", f"{home}/.claude",
        "--bind-try", f"{home}/.claude.json", f"{home}/.claude.json",
        "--ro-bind-try", f"{home}/.local/bin", f"{home}/.local/bin",
        "--ro-bind-try", f"{home}/.local/share/claude", f"{home}/.local/share/claude",
    ]
    binary = shutil.which(config.AGENT_CLI, path=agent_env().get("PATH"))
    if binary:
        real = os.path.realpath(binary)
        for p in {binary, real}:
            argv += ["--ro-bind-try", p, p]
    # None for an automation's task run that reaches no repository: it does
    # not get one bound, which is the whole point of the column (rule 25).
    if git_dir is not None:
        argv += ["--ro-bind", str(git_dir), str(git_dir)]
        entry = git_dir / "worktrees" / worktree.name
        if entry.is_dir():
            argv += ["--bind", str(entry), str(entry)]
    argv += ["--bind", str(worktree), str(worktree), "--chdir", str(worktree)]
    for f in files:
        if f is not None:
            argv += ["--ro-bind-try", str(f), str(f)]
    return argv + [*preview.BWRAP_NAMESPACES, "--"]


def sandbox_usable() -> bool:
    from . import preview
    return preview.sandbox_available()


def build_command(task: str, policy: dict[str, Any],
                  prompt_file: Path | None = None,
                  mcp_config: Path | None = None) -> list[str]:
    """The exact command line a run executes.

    Three flags are unconditional and matter more than they look. Without them a
    run inherits whatever this machine has configured globally: every MCP server
    the user has connected, every enabled plugin, every skill on disk. That is
    tens of thousands of tokens on *every request in the loop*, and — the part
    that is not about money — it hands a card-driven agent live tools for the
    user's mail and files. The worktree is the blast radius for the filesystem;
    these are what make it the blast radius for everything else.
    """
    cmd = [config.AGENT_CLI, "-p", task,
           "--output-format", "stream-json", "--verbose",
           "--permission-mode", permission_mode(policy),
           "--strict-mcp-config",              # no connected accounts
           "--setting-sources", "project",     # no user plugins
           "--disable-slash-commands"]         # no user skills
    if policy.get("model"):
        cmd += ["--model", policy["model"]]
    if policy.get("fallback_model"):
        cmd += ["--fallback-model", policy["fallback_model"]]
    if policy.get("advisor"):
        cmd += ["--advisor", policy["advisor"]]
    if policy.get("effort"):
        cmd += ["--effort", policy["effort"]]
    if policy.get("autocompact"):
        cmd += ["--autocompact", policy["autocompact"]]
    replace = policy.get("prompt_mode") == "replace"
    if prompt_file is not None and policy.get("system_prompt"):
        # A file, not argv: instructions run to hundreds of lines and argv has a
        # limit that would truncate them without saying so.
        cmd += ["--system-prompt-file" if replace else "--append-system-prompt-file",
                str(prompt_file)]
    if policy.get("exclude_dynamic_prompt") and not replace:
        cmd += ["--exclude-dynamic-system-prompt-sections"]
    if policy.get("allow_subagents"):
        # resolve_policy already emptied these unless the role allows subagents;
        # checked again here so an old snapshot cannot carry them past it.
        if policy.get("subagents"):
            cmd += ["--agents", policy["subagents"]]
        if policy.get("subagent_prompt"):
            # Attached with `=`: this is free text, and a separate argument
            # that began with `--` would be read as a flag.
            cmd += [f"--append-subagent-system-prompt={policy['subagent_prompt']}"]
        if policy.get("forward_subagent_text"):
            cmd += ["--forward-subagent-text"]
    if policy.get("permission_prompts") == "none":
        cmd += ["--permission-prompts", "none"]
    if mcp_config is not None:
        # Still --strict-mcp-config: this file is the whole MCP world the run
        # sees, and it holds one server, gatekeep's own relay.
        cmd += ["--mcp-config", str(mcp_config),
                "--permission-prompt-tool", relay.PROMPT_TOOL]
    # Each entry is its own argv element because a permission rule such as
    # `Bash(git diff:*)` contains a space that a joined string would split.
    for flag, key in (("--tools", "tools"),
                      ("--allowedTools", "allowed_tools"),
                      ("--disallowedTools", "disallowed_tools")):
        values = policy.get(key) or []
        if values:
            cmd += [flag, *values]
    if policy.get("max_budget_usd"):
        cmd += ["--max-budget-usd", str(policy["max_budget_usd"])]
    if policy.get("restricted"):
        cmd += ["--restricted"]
    if policy.get("json_schema"):
        cmd += ["--json-schema", policy["json_schema"]]
    if policy.get("include_hook_events"):
        cmd += ["--include-hook-events"]
    if policy.get("no_session_persistence"):
        cmd += ["--no-session-persistence"]
    return cmd


def permission_mode(policy: dict[str, Any]) -> str:
    """The narrower of the role's mode and the server's.

    A role may tighten GATEKEEP_PERMISSION_MODE and never loosen it: the server
    setting is the operator's floor, and a role is text anyone with a session
    can edit. A mode outside the known order is the operator's own choice and
    is left alone.
    """
    server = config.PERMISSION_MODE
    wanted = policy.get("permission_mode") or ""
    if not wanted or wanted not in roles.MODE_ORDER:
        return server
    if server not in roles.MODE_ORDER:
        return server
    return min(wanted, server, key=roles.MODE_ORDER.index)


def run_status(run_id: int) -> str:
    with cursor() as conn:
        row = conn.execute("SELECT status FROM agent_runs WHERE id=?",
                           (run_id,)).fetchone()
    return row["status"] if row else "cancelled"


def _pump(stream, sink, on_close=None) -> None:
    """Drain one pipe until it closes. Both pipes get one of these.

    stderr needs it as much as stdout: reading stderr only after the process
    exits deadlocks the moment the CLI writes more than a pipe buffer, because
    it blocks writing while the worker blocks reading the other pipe.
    """
    try:
        for line in stream:
            sink(line)
    except (ValueError, OSError):
        pass                          # the pipe went away with the process
    finally:
        if on_close is not None:
            on_close()


# Exit codes the worker invents for the ways it stops a run itself. Kept
# distinct so the board can say which one happened.
EXIT_TIMEOUT = 124
EXIT_TURNS = 125
EXIT_STALLED = 126
EXIT_CANCELLED = 130

_IDLE = object()          # the queue had nothing this tick, which is not EOF


def run_cli(run_id: int, worktree: Path, task: str, policy: dict[str, Any],
            prompt_file: Path | None = None,
            account: HostAccount | None = None,
            mcp_config: Path | None = None,
            sandbox: list[str] | None = None) -> tuple[int, str, dict[str, Any]]:
    """Drive the CLI, streaming its output into run_events.

    Returns (exit_code, summary, stats).

    The loop is driven by a queue rather than by iterating stdout, because the
    three things that must be able to stop a run — the deadline, the turn
    budget, and a human pressing Stop — have to be checked whether or not the
    CLI has said anything. Iterating the pipe directly means a process that
    hangs silently is never noticed, and the single-threaded worker stops
    making progress at all.

    `account` is set when the run belongs to another server account; `worktree`
    is then that account's copy, and the CLI runs as it.
    """
    cmd = build_command(task, policy, prompt_file, mcp_config)
    timeout = policy.get("timeout_seconds") or config.RUN_TIMEOUT_SECONDS
    bits = [f"--permission-mode {permission_mode(policy)}"]
    if mcp_config is not None:
        bits.append("--permission-prompt-tool (asks you)")
    if policy.get("slug"):
        bits.append(f"--role {policy['slug']}")
    if policy.get("model"):
        bits.append(f"--model {policy['model']}")
    if policy.get("effort"):
        bits.append(f"--effort {policy['effort']}")
    if policy.get("allow_subagents"):
        bits.append("(subagents allowed)")
    if policy.get("max_budget_usd"):
        bits.append(f"--max-budget-usd {policy['max_budget_usd']}")
    if account is not None:
        bits.append(f"(as {account.name})")
    if sandbox:
        bits.append("(sandboxed)")
    log_event(run_id, "system", f"$ {config.AGENT_CLI} -p … " + " ".join(bits))

    try:
        if account is None:
            proc = subprocess.Popen(
                (sandbox or []) + cmd, cwd=str(worktree), env=agent_env(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                errors="replace", bufsize=1, start_new_session=True)
        else:
            # The account's supervisor holds its own deadline a little past ours,
            # so a gatekeep that dies mid-run still leaves nothing running.
            proc = hostaccount.popen(account, cmd, cwd=str(worktree),
                                     timeout=timeout + 60,
                                     extra_env={**git_identity(), **cli_limits()})
    except OSError as exc:
        log_event(run_id, "error", f"could not start {config.AGENT_CLI}: {exc}")
        return 1, str(exc), {}

    lines: queue.Queue = queue.Queue()
    errors: deque[str] = deque(maxlen=200)
    # stdout closing is what ends the loop, so its pump posts the sentinel.
    threading.Thread(target=_pump, daemon=True,
                     args=(proc.stdout, lines.put, lambda: lines.put(None))).start()
    threading.Thread(target=_pump, daemon=True,
                     args=(proc.stderr, errors.append)).start()

    summary, stats = "", {}
    last_said = ""            # the agent's own last words, if the result drops them
    turns = 0
    budget = policy.get("max_turns") or 0
    deadline = time.time() + timeout
    stall = stall_seconds()
    heard_at = time.time()
    checked_at = 0.0
    kept = transcript.Writer(run_id)

    def stop(code: int, message: str) -> tuple[int, str, dict[str, Any]]:
        _kill_group(proc)
        log_event(run_id, "error", message)
        return code, summary or message, stats

    try:
        while True:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                line = _IDLE
            if line is None:
                break                             # stdout closed: the CLI is done
            if line is not _IDLE:
                heard_at = time.time()
                line = line.strip()
                if line:
                    kept.write(line)
                    found = summarize_line(line)
                    if found:
                        log_event(run_id, found[0], found[1])
                    text = final_text(line)
                    if text:
                        summary = text
                    else:
                        said = assistant_text(line)
                        if said:
                            last_said = said
                    found_stats = result_stats(line)
                    if found_stats:
                        stats = found_stats
                    if is_turn(line):
                        turns += 1
                        # Checked here, on the turn itself: a run that never
                        # goes quiet would otherwise run its whole budget past
                        # the line before the idle tick below got a look.
                        if budget and turns > budget:
                            return stop(EXIT_TURNS,
                                        f"stopped at the {budget}-turn budget")
                continue                          # drain what is queued first

            # Only reached on an idle tick, so a chatty run is not slowed by it
            # and a silent one is still checked twice a second.
            if time.time() > deadline:
                return stop(EXIT_TIMEOUT, f"timed out after {timeout}s")
            if time.time() - heard_at > stall:
                return stop(EXIT_STALLED, f"stopped: nothing printed for {stall}s")
            if time.time() - checked_at > 2:
                checked_at = time.time()
                if run_status(run_id) in TERMINAL:
                    return stop(EXIT_CANCELLED, "run was stopped")

        code = proc.wait(timeout=60)
        if getattr(proc, "gatekeep_supervised", False):
            hostaccount.release(proc)
    except Exception as exc:                      # noqa: BLE001 - reported to the run
        _kill_group(proc)
        log_event(run_id, "error", f"worker error: {exc}")
        return 1, str(exc), stats
    finally:
        kept.close()
        _record_transcript(run_id, kept)

    if budget and turns > budget:
        return stop(EXIT_TURNS, f"stopped at the {budget}-turn budget")
    if code != 0:
        err = "".join(errors).strip()
        if err:
            log_event(run_id, "error", err[-4000:])
    # `summary` is empty when the CLI stopped for a reason of its own: its
    # result event carries the reason and no text. The agent had usually
    # already said its piece, and that piece is the run's product — a
    # review's verdict, an implement's account of what it did.
    return code, summary or last_said, stats


# A verbose suite is thousands of lines and the run log renders whole in the UI.
# The interesting parts of a failure are the start and the end.
VERIFY_HEAD_LINES = 40
VERIFY_TAIL_LINES = 60


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill the whole process group. proc.kill() would only reach the shell.

    Not for a process running as another account, which gatekeep may not signal:
    that one is stopped by closing its stdin, and its supervisor kills the group.
    """
    if getattr(proc, "gatekeep_supervised", False):
        hostaccount.release(proc)
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        proc.kill()


def _log_output(run_id: int, out: str, kind: str = "verify") -> None:
    """Log captured output as at most two events, head and tail."""
    lines = (out or "").strip().splitlines()
    if not lines:
        return
    if len(lines) <= VERIFY_HEAD_LINES + VERIFY_TAIL_LINES:
        log_event(run_id, kind, "\n".join(lines))
        return
    omitted = len(lines) - VERIFY_HEAD_LINES - VERIFY_TAIL_LINES
    log_event(run_id, kind, "\n".join(lines[:VERIFY_HEAD_LINES]))
    log_event(run_id, kind,
              f"… {omitted} lines omitted …\n"
              + "\n".join(lines[-VERIFY_TAIL_LINES:]))


def run_verify(run_id: int | None, worktree: Path, command: str,
               account: HostAccount | None = None,
               label: str = "verify", *, sink: list[str] | None = None,
               timeout: int | None = None, name: str = "") -> tuple[str, int | None]:
    """Run the repo's own check inside the worktree. Returns (status, exit_code).

    ``shell=True`` so a repo declares what someone would actually type, and
    ``start_new_session`` so a timeout can kill the whole group — killing the
    shell alone would orphan the test run still holding the worktree.

    `label` is the event kind: 'verify' after the agent, 'setup' before it.
    The setup command is the same thing run at the other end of the run, so
    it is the same code. `sink` collects what the command printed, for a
    caller that keeps it as a check row; `timeout` is a per-check limit and
    never exceeds VERIFY_TIMEOUT_SECONDS; `name` is a check from the checks
    file, and only the log's wording changes for it.
    """
    limit = min(timeout or config.VERIFY_TIMEOUT_SECONDS, config.VERIFY_TIMEOUT_SECONDS)
    # The command itself is not echoed: run_events is readable by any token the
    # owner minted, and access.repo_json deliberately keeps it owner-only.
    what = f"check '{name}'" if name and name != label else f"the repository's {label} command"
    log_event(run_id, label, f"running {what}")
    if account is not None:
        return _verify_as(run_id, worktree, command, account, label, sink=sink,
                          timeout=limit, name=name)
    try:
        proc = subprocess.Popen(
            command, cwd=str(worktree), env=check_env(), shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            errors="replace", start_new_session=True)
    except OSError as exc:
        # 'error', not 'failed': a check that could not start has not judged the
        # code. Reporting it as the repository's verdict is the same confusion
        # the 'error' status exists to prevent.
        log_event(run_id, "error", f"could not start the {label} command: {exc}")
        return "error", None

    try:
        # communicate(), not wait(): with a pipe attached, wait() deadlocks the
        # moment the buffer fills, which any real suite does within seconds.
        out, _ = proc.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            out, _ = proc.communicate(timeout=30)
        except Exception:              # noqa: BLE001 - output is a nicety, the kill is not
            # Something outside the group is still holding the pipe. Let go of it
            # ourselves rather than block, and reap what we can.
            out = ""
            _kill_group(proc)
            if proc.stdout is not None:
                proc.stdout.close()
            proc.poll()
            log_event(run_id, "error",
                      f"the {label} command left a process behind after the kill")
        _log_output(run_id, out, label)
        if sink is not None:
            sink.append(out or "")
        log_event(run_id, "error", f"{name or label} timed out after {limit}s")
        return "timeout", 124

    code = proc.returncode
    _log_output(run_id, out, label)
    if sink is not None:
        sink.append(out or "")
    if code == 0:
        log_event(run_id, label, f"{name or label} passed")
        return "passed", 0
    log_event(run_id, "error", f"{name or label} failed (exit {code})")
    return "failed", code


def _verify_as(run_id: int | None, copy: Path, command: str,
               account: HostAccount, label: str = "verify", *,
               sink: list[str] | None = None,
               timeout: int | None = None, name: str = "") -> tuple[str, int | None]:
    """The verify command, as the run's account, in its copy.

    Its copy and not gatekeep's worktree: the command is what the repository says
    checks it, and a run that belongs to an account is checked with that
    account's authority, not gatekeep's.
    """
    limit = timeout or config.VERIFY_TIMEOUT_SECONDS
    try:
        # No git identity here either: the check is the repository's, and it
        # decides who its own commits are by.
        proc = hostaccount.popen(account, ["/bin/sh", "-c", command], cwd=str(copy),
                                 timeout=limit, merge_stderr=True)
    except OSError as exc:
        log_event(run_id, "error", f"could not start the {label} command: {exc}")
        return "error", None
    chunks: list[str] = []
    reader = threading.Thread(target=_pump, daemon=True,
                              args=(proc.stdout, chunks.append))
    reader.start()
    started = time.time()
    try:
        code = proc.wait(timeout=limit + 60)
    except subprocess.TimeoutExpired:
        code = None
    timed_out = code is None or time.time() - started >= limit
    hostaccount.release(proc)
    reader.join(timeout=10)
    _log_output(run_id, "".join(chunks), label)
    if sink is not None:
        sink.append("".join(chunks))
    if timed_out:
        log_event(run_id, "error", f"{name or label} timed out after {limit}s")
        return "timeout", 124
    if code == 0:
        log_event(run_id, label, f"{name or label} passed")
        return "passed", 0
    log_event(run_id, "error", f"{name or label} failed (exit {code})")
    return "failed", code


# Worst first, for the one word a run's verify column gets when several
# checks ran. A timeout or an error beats a failure because it decides the
# retry: the same command would time out again (rule 22).
_CHECK_ORDER = ("timeout", "error", "failed")


def run_checks(run_id: int | None, workdir: Path, todo: list[checks.Check],
               account: HostAccount | None, repo: sqlite3.Row, git_dir: Path,
               head: str, card_id: int | None = None) -> tuple[str, int | None, str]:
    """Run every check in `todo`, in order, all of them even after one fails,
    so the next pass reads all of them at once. Returns (status, exit_code,
    note): one word for the run, the first failing exit code, and a sentence
    naming what did not pass. One check row per check, whoever asked.
    """
    worst = "passed"
    worst_code: int | None = 0
    failed: list[str] = []
    for check in todo:
        started_at = now()
        if check.error:
            # A checks file that could not be read never runs anything. It is
            # 'error', not 'failed': the branch cannot fix the base's file,
            # and a retry would read the same file (rule 22).
            log_event(run_id, "error", check.error)
            status, code, printed = "error", None, check.error
        else:
            sink: list[str] = []
            status, code = run_verify(run_id, workdir, check.command, account,
                                      sink=sink, timeout=check.timeout or None,
                                      name=check.name)
            printed = "".join(sink)
        record_check(run_id, card_id, repo, git_dir, head, check.kind, check.name,
                     status, code, printed, started_at)
        if status != "passed":
            failed.append(f"{check.name} {status}" + (f" (exit {code})" if code is not None
                                                      and status == "failed" else ""))
            if worst == "passed" or _CHECK_ORDER.index(status) < _CHECK_ORDER.index(worst):
                worst, worst_code = status, code
    note = ", ".join(failed)
    return worst, worst_code, note


def worktree_head(worktree: Path) -> str:
    """The commit the worktree is sitting on, '' when it cannot be read.

    An empty string is the honest answer for a branch with no commits yet, and
    it compares unequal to any real sha — so a caller asking "did the tip
    move" gets "no" rather than an exception on a repository's first run.
    """
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(worktree),
                         capture_output=True, text=True, check=False)
    return out.stdout.strip() if out.returncode == 0 else ""


def dirty_paths(worktree: Path) -> list[str]:
    """Every path the run touched, including both halves of a rename.

    `-z` because a filename may contain a newline, which the porcelain format
    would otherwise quote and this would then have to unquote. `-uall` because
    the default collapses a new directory to `docs/`, and a write scope that
    only ever sees `docs/` cannot tell `docs/specs/card-1.md` from anything
    else the run dropped in there.
    """
    out = subprocess.run(["git", "status", "--porcelain", "-z", "-uall"],
                         cwd=str(worktree),
                         capture_output=True, text=True, check=False).stdout
    fields = [f for f in out.split("\0") if f]
    paths: list[str] = []
    expect_origin = False
    for field in fields:
        if expect_origin:
            # The old name of a rename, emitted as a bare field after its entry.
            paths.append(field)
            expect_origin = False
            continue
        status, _, path = field[:2], field[2:3], field[3:]
        if path:
            paths.append(path)
        expect_origin = "R" in status or "C" in status
    return paths


def commit_worktree(run_id: int, worktree: Path, branch: str, subject: str,
                    write_scope: str = "code") -> str | None:
    """Commit what the run was allowed to leave. Returns the sha, or None.

    This is where a role's write scope stops being a request and becomes a fact.
    The CLI cannot confine a file tool to a directory, so a spec agent that
    decides to implement the feature really does write the source file — and
    then it is never staged, and the branch a human reviews contains only the
    specification. Discards are logged rather than dropped silently, because a
    run whose work vanished with no explanation is worse than the bug this
    prevents.
    """
    paths = dirty_paths(worktree)
    if not paths:
        log_event(run_id, "system", "no file changes — nothing to commit")
        return None

    keep, drop = roles.partition_paths(paths, write_scope)
    if drop:
        shown = ", ".join(sorted(drop)[:20])
        more = f" (+{len(drop) - 20} more)" if len(drop) > 20 else ""
        log_event(run_id, "policy",
                  f"write scope '{write_scope}' discarded {len(drop)} path(s): "
                  f"{shown}{more}")
    if not keep:
        log_event(run_id, "system",
                  "nothing left to commit once the write scope was applied")
        return None

    subject = (subject.strip().splitlines() or ["agent run"])[0][:72]
    # Staged from stdin, NUL-separated: a long change set would otherwise blow
    # past ARG_MAX, and an odd filename would need quoting.
    subprocess.run(["git", "add", "--pathspec-from-file=-", "--pathspec-file-nul", "--"],
                   cwd=str(worktree), check=True, capture_output=True,
                   input="\0".join(keep).encode())
    commit = subprocess.run(
        ["git", "-c", f"user.name={config.AGENT_GIT_NAME}",
         "-c", f"user.email={config.AGENT_GIT_EMAIL}",
         "commit", "-m", subject, "-m", f"Run #{run_id} on {branch}."],
        cwd=str(worktree), capture_output=True, text=True, check=False)
    if commit.returncode != 0:
        log_event(run_id, "error", commit.stderr.strip()[:2000])
        return None
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(worktree),
                         capture_output=True, text=True, check=True).stdout.strip()
    log_event(run_id, "commit",
              f"committed {sha[:7]} on {branch} ({len(keep)} files)")
    return sha


def record_check(run_id: int, card_id: int | None, repo: sqlite3.Row, git_dir: Path,
                 head: str, kind: str, name: str, status: str, code: int | None,
                 output: str, started_at: str | None = None) -> None:
    """The check's verdict as a row bound to the commit it judged (checks.py).
    The run's own verify columns stay: rule 22 reads them to decide a retry.
    The row is what the pull and the gate read instead of the run."""
    try:
        base = gitcmd.resolve(git_dir, repo["default_branch"])
    except gitcmd.GitError:
        base = ""
    with cursor() as conn:
        pull_id = None
        if card_id:
            card = conn.execute("SELECT pull_number FROM cards WHERE id=?",
                                (card_id,)).fetchone()
            if card is not None and card["pull_number"]:
                pull = conn.execute("SELECT id FROM pulls WHERE repo_id=? AND number=?",
                                    (repo["id"], card["pull_number"])).fetchone()
                pull_id = pull["id"] if pull is not None else None
        checks.record(conn, repo_id=repo["id"], kind=kind, name=name, head_sha=head,
                      base_sha=base, status=status, exit_code=code, output=output,
                      run_id=run_id, pull_id=pull_id, started_at=started_at)


def land_card(run_id: int, card_id: int | None, branch: str, outcome: str) -> None:
    """Place the run's card according to how the run actually ended.

    ``backlog`` — the run did not succeed: it failed, timed out, was stopped, or
                  its check did not pass. The card goes back to where a person
                  decides, with its branch kept so the work is there to look
                  at. Never back to `ready`: that column means "queued", and a
                  card that just failed is not queued for anything.
    ``review``  — a run with no stage landed a branch; the old, un-staged path.
    ``hold``    — leave it where it is; only the branch is recorded.
    """
    if not card_id:
        return
    with cursor() as conn:
        card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        if card is None:
            return
        if outcome == "hold" or not pipeline.land(conn, card_id, outcome, branch):
            conn.execute("UPDATE cards SET branch=?, updated_at=? WHERE id=?",
                         (branch, now(), card_id))


def commit_subject(run: sqlite3.Row) -> str:
    """The card's title, which is what a reader of `git log` wants to see."""
    if run["card_id"]:
        with cursor() as conn:
            card = conn.execute("SELECT title FROM cards WHERE id=?",
                                (run["card_id"],)).fetchone()
        if card and card["title"].strip():
            return card["title"].strip()
    first = (run["task"] or "").strip().splitlines()
    return first[0] if first else "agent run"


def branch_exists(git_dir: Path, branch: str) -> bool:
    return subprocess.run(
        ["git", "--git-dir", str(git_dir), "show-ref", "--verify", "--quiet",
         f"refs/heads/{branch}"], capture_output=True).returncode == 0


def _branch_carries_work(git_dir: Path, repo: sqlite3.Row, run: sqlite3.Row,
                         branch: str) -> bool:
    """Whether a run that committed nothing still left a branch worth checking.

    An implement pass that finds the work already there — an earlier run
    timed out after committing — changes nothing, and the old rule skipped
    the check and sent the branch to review unverified. What goes to review
    is the branch, so the branch is what gets checked. Only for the coding
    stages: a spec never commits, and a review follows a check already run.
    """
    if (run["stage"] or "") not in ("implement", ""):
        return False
    return gitcmd.commits_ahead(git_dir, repo["default_branch"], branch) >= 1


def advance_card(run_id: int, card_id: int | None, branch: str) -> None:
    """Land a successful run's card by the stage it was sent to.

    spec       -> the plan is posted on the issue and handed to the implement
                  agent, as gatekeep, once. A plan with open questions or no
                  Done-when list, or a board with no implement agent, waits
                  in Backlog instead.
    implement  -> handed to the review agent when the board names one, as
                  gatekeep, once. With no reviewer the pull opens now.
    review     -> the verdict is posted on the issue. An explicit approve opens
                  the pull and the card waits in Review for a person; anything
                  else sends it back to Backlog with the findings, and nothing
                  re-implements on its own.
    (none)     -> the pre-stage path: Review, with a branch.
    """
    if not card_id:
        return
    pull = handed = None
    note = which = ""
    logs: list[tuple[str, str]] = []      # written after the transaction closes
    with cursor() as conn:
        card, repo, board = _card_context(conn, card_id)
        if card is None:
            return
        finished = conn.execute(
            """SELECT r.*, a.name AS agent_name FROM agent_runs r
               JOIN agents a ON a.id = r.agent_id WHERE r.id=?""",
            (run_id,)).fetchone()
        stage = card["stage"]
        if repo is None or finished is None:
            stage = ""

        if stage == "spec":
            posted = pipeline.report_to_issue(conn, repo, card, finished,
                                              "## Spec")
            # The plan's own estimate of the build, written before the handoff
            # so it is what picks the builder, and rewritten by every plan: one
            # that says nothing puts the card back on the default builder.
            plan = finished["summary"] or ""
            size = pipeline.spec_size(plan)
            # What keeps the plan from being built on its own, if anything,
            # kept on the card so the page can say which and the Build button
            # can warn. A person pressing Build is the decision; only this
            # automatic hop refuses.
            gap = ("questions" if pipeline.open_questions(plan)
                   else "done-when" if not pipeline.spec_done_when(plan) else "")
            conn.execute("UPDATE cards SET size=?, plan_gap=? WHERE id=?",
                         (size, gap, card_id))
            card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            which = f"{size} build" if size else ""
            why = ""
            if not posted:
                why = "no linked issue to post it on"
            elif gap == "questions":
                why = "the plan has open questions — waiting for you"
            elif gap == "done-when":
                why = "the plan has no Done-when list — waiting for you"
            else:
                # The plan is the brief, so building it is gatekeep's one free
                # hop, as review is after an implement: once per plan, and a
                # spec is never retried, so nothing here can loop.
                try:
                    handed, _ = pipeline.auto_dispatch(conn, repo, board, card,
                                                       "implement", branch,
                                                       counted=False)
                except pipeline.BudgetExceeded:
                    why = "the monthly budget is spent — waiting for you"
                else:
                    if handed is None:
                        why = "no implement agent set under Pipeline — waiting for you"
            if handed is None:
                pipeline.land(conn, card_id, "backlog", branch)
            note = ("plan posted — building it" if handed is not None
                    else f"plan posted — {why}" if posted
                    else f"plan finished — {why}")
        elif stage == "implement":
            git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
            stalled = False
            if gitcmd.commits_ahead(git_dir, repo["default_branch"], branch) < 1:
                # Nothing on the branch: nothing to review and nothing to pull.
                # Not a retry either — "nothing to do" is an answer, and the
                # same question would get it again.
                pipeline.land(conn, card_id, "backlog", branch)
                note = "the agent changed nothing — waiting for you"
                stalled = True
            elif (finished["head_sha"]
                  and pipeline.reviewed_tip(conn, card_id) == finished["head_sha"]):
                # The reviewer has already given a verdict on this exact tree.
                # Sending it back would ask the same question a second time and
                # get the same answer, and that pair is a loop that only stops
                # when the passes run out — so it stops here instead, with the
                # two of them disagreeing about a branch neither is changing.
                pipeline.land(conn, card_id, "backlog", branch)
                note = ("the branch has not changed since the last review "
                        "— waiting for you")
                # In the run log as well as the phone: a person opening the
                # card needs to see why it stopped where it did.
                logs.append(("system", "the branch has not changed since the "
                                       "last review — not reviewing it again"))
                stalled = True
            elif pipeline.stage_agent(board, "review"):
                try:
                    handed, _ = pipeline.auto_dispatch(conn, repo, board, card,
                                                       "review", branch, counted=False)
                except pipeline.BudgetExceeded as exc:
                    # Not a pull without a review: the branch waits in Backlog
                    # until a person raises the budget or opens the pull by hand.
                    logs.append(("error", f"could not hand on to review: {exc}"))
                    pipeline.land(conn, card_id, "backlog", branch)
                    note = "the monthly budget is spent — review not run, waiting for you"
                    stalled = True
                else:
                    if handed is None:
                        logs.append(("error", "could not hand on to review"))
            if handed is None and not stalled:
                handed, pull, note = _pull_or_endpoints(
                    conn, repo, board, card, finished, None, branch,
                    "no reviewer set — waiting for you")
        elif stage == "review":
            verdict = pipeline.review_verdict(finished["summary"] or "")
            head = {"approve": "## Review — approved",
                    "changes": "## Review — changes requested"}.get(
                        verdict, "## Review — no verdict given")
            pipeline.report_to_issue(conn, repo, card, finished, head)
            kept = pipeline.store_findings(conn, finished, repo["id"], card_id)
            if kept:
                logs.append(("system", f"kept {kept} finding(s) from the review"))
            if verdict == "approve":
                implemented = pipeline.last_run(conn, card_id, "implement") or finished
                handed, pull, note = _pull_or_endpoints(
                    conn, repo, board, card, implemented, finished, branch,
                    "approved by the reviewer")
            else:
                # Back to the implementer, with the findings on the issue —
                # by itself when the repository's loop allows it, else by a
                # person. A missing verdict goes the same way: the reviewer's
                # text is still the best brief the next pass has.
                why = ""
                try:
                    handed, which = pipeline.auto_dispatch(
                        conn, repo, board, card, "implement", branch)
                except pipeline.BudgetExceeded:
                    why = "the monthly budget is spent — waiting for you"
                else:
                    why = "" if handed is not None else which
                if handed is None:
                    pipeline.land(conn, card_id, "backlog", branch)
                    note = ("the reviewer asked for changes" if verdict == "changes"
                            else "the review gave no verdict")
                    note += f" — {why}" if why else " — back in Backlog"
        elif stage == "endpoints":
            # The report's last line is the verdict, parsed with the review's
            # bias: absent or hedged is fail. The verdict is also a check row
            # on the head, so a second review of the same tree skips this hop.
            verdict = pipeline.endpoint_verdict(finished["summary"] or "")
            pipeline.report_to_issue(conn, repo, card, finished,
                                     "## Endpoints — passed" if verdict == "pass"
                                     else "## Endpoints — failed")
            git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
            try:
                base_sha = gitcmd.resolve(git_dir, repo["default_branch"])
            except gitcmd.GitError:
                base_sha = ""
            checks.record(conn, repo_id=repo["id"], kind="endpoints", name="endpoints",
                          head_sha=finished["head_sha"], base_sha=base_sha,
                          status="passed" if verdict == "pass" else "failed",
                          exit_code=None, run_id=run_id,
                          output=(finished["summary"] or "")[:4000])
            if verdict == "pass":
                implemented = pipeline.last_run(conn, card_id, "implement") or finished
                review = pipeline.last_run(conn, card_id, "review")
                pull = pipeline.open_pull_for_card(conn, repo, card, implemented,
                                                   review=review)
                pipeline.land(conn, card_id, "review", branch)
                note = "the endpoint check passed"
            else:
                # Exactly as a review that asked for changes: the report is
                # the next pass's brief, by itself under the loop or by a person.
                why = ""
                try:
                    handed, which = pipeline.auto_dispatch(
                        conn, repo, board, card, "implement", branch)
                except pipeline.BudgetExceeded:
                    why = "the monthly budget is spent — waiting for you"
                else:
                    why = "" if handed is not None else which
                if handed is None:
                    pipeline.land(conn, card_id, "backlog", branch)
                    note = "the endpoint check failed" + (f" — {why}" if why
                                                          else " — back in Backlog")
        else:
            pipeline.land(conn, card_id, "review", branch)
            note = ""

    if pull is not None:
        # The gate's first look, the moment the pull exists: a row a person
        # can read before the sweep's next tick.
        try:
            with cursor() as conn:
                repo_row = conn.execute(
                    """SELECT r.*, u.username AS owner_name FROM repos r
                       JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
                    (pull["repo_id"],)).fetchone()
                fresh = conn.execute("SELECT * FROM pulls WHERE id=?",
                                     (pull["id"],)).fetchone()
                if repo_row is not None and fresh is not None:
                    decided = mergegate.evaluate(conn, repo_row, fresh)
                    logs.append(("system", f"merge gate: {decided['decision']} "
                                           f"(decision #{decided['id']}, {decided['mode']})"))
        except Exception as exc:              # noqa: BLE001 - the pull is open either way
            logs.append(("error", f"merge gate could not evaluate the pull: {exc}"))

    for kind, message in logs:
        log_event(run_id, kind, message)
    if pull is not None:
        log_event(run_id, "pull", f"opened pull #{pull['number']} for {branch}")
    if handed is not None:
        target = handed["stage"] or ("review" if stage == "implement" else "implement")
        log_event(run_id, "system", f"handed on to {target} as run #{handed['id']}"
                  + (f" ({which})" if which else ""))
    else:
        _needs_eyes(run_id, note)


def _pull_or_endpoints(conn: sqlite3.Connection, repo: sqlite3.Row, board: sqlite3.Row,
                       card: sqlite3.Row, implemented: sqlite3.Row,
                       review: sqlite3.Row | None, branch: str,
                       note: str) -> tuple[sqlite3.Row | None, sqlite3.Row | None, str]:
    """The last hop before a pull opens. On a repository with a start command
    and a checker named under Pipeline, the head is booted and its routes
    called first, once per tree, as gatekeep and free of the pass count like
    the review; otherwise, or once that has passed, the pull opens now.
    Returns (handed run, pull, note)."""
    head = implemented["head_sha"] or ""
    if pipeline.wants_endpoints(conn, repo, board, head):
        try:
            handed, _ = pipeline.auto_dispatch(conn, repo, board, card, "endpoints",
                                               branch, counted=False)
        except pipeline.BudgetExceeded:
            pipeline.land(conn, card["id"], "backlog", branch)
            return None, None, "the monthly budget is spent — endpoint check not run, waiting for you"
        if handed is not None:
            return handed, None, ""
        # A checker that could not be opened is not a reason to skip the
        # check: the card waits with the reason rather than reaching a pull
        # its owner asked to have checked first.
        pipeline.land(conn, card["id"], "backlog", branch)
        return None, None, "could not hand on to the endpoint check — waiting for you"
    pull = pipeline.open_pull_for_card(conn, repo, card, implemented, review=review)
    pipeline.land(conn, card["id"], "review", branch)
    return None, pull, note


def _card_context(conn: sqlite3.Connection, card_id: int) -> tuple[
        sqlite3.Row | None, sqlite3.Row | None, sqlite3.Row | None]:
    """The card, its repository (with owner_name) and its board."""
    card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
    if card is None:
        return None, None, None
    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN boards b ON b.repo_id = r.id
           JOIN users u ON u.id = r.owner_id
           WHERE b.id=?""", (card["board_id"],)).fetchone()
    board = conn.execute("SELECT * FROM boards WHERE id=?",
                         (card["board_id"],)).fetchone()
    return card, repo, board


def hand_back(run_id: int, card_id: int | None, branch: str, *,
              again: bool) -> None:
    """Where a run that did not succeed leaves its card, and the one message
    about it.

    `again` says a fresh run could fix this: the agent ran out of time, money
    or turns, exited badly, or its check failed — and the failure is on the
    issue by now, so the next pass starts from it. With the repository's loop
    on and passes left, the stage runs again on the same branch. Otherwise,
    and for a failure a retry cannot change (setup, sandbox, the worker
    itself), the card waits in Backlog. Either way the phone hears once,
    and hears where the card went.
    """
    handed = None
    note = ""
    stage = ""
    if card_id and again:
        with cursor() as conn:
            card, repo, board = _card_context(conn, card_id)
            stage = card["stage"] if card is not None else ""
            # Not a spec: it asks a person things, and a second one asks the
            # same things. The coding stages are the ones a retry can fix.
            if repo is not None and stage in ("implement", "review", "endpoints"):
                try:
                    handed, note = pipeline.auto_dispatch(
                        conn, repo, board, card, stage, branch)
                except pipeline.BudgetExceeded:
                    note = "the monthly budget is spent — waiting for you"
    if handed is not None:
        note = f"{stage} runs again as run #{handed['id']} ({note})"
        log_event(run_id, "system", note)
    else:
        land_card(run_id, card_id, branch, "backlog")
        if note:
            log_event(run_id, "system", note)
    with cursor() as conn:
        notify.emit(conn, "failed", run_id, note)


def _needs_eyes(run_id: int, note: str = "") -> None:
    with cursor() as conn:
        notify.emit(conn, "review", run_id, note)


def _record_transcript(run_id: int, kept: transcript.Writer) -> None:
    if kept.failed:
        log_event(run_id, "error", f"transcript not kept: {kept.failed}")
    if not kept.kept:
        return
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET transcript_path=? WHERE id=?",
                     (kept.path.name, run_id))
    if kept.truncated:
        log_event(run_id, "system",
                  f"transcript cut at {config.TRANSCRIPT_MAX_BYTES} bytes")


def _record_commit(run_id: int, sha: str | None, head: str = "") -> None:
    """What this run wrote, and what the branch reads as now. The second is
    recorded even when the first is empty — a run that committed nothing still
    leaves a tip, and that tip is how the next stage knows whether it is being
    shown a tree an earlier stage already saw."""
    if not sha and not head:
        return
    with cursor() as conn:
        if sha:
            conn.execute("UPDATE agent_runs SET commit_sha=? WHERE id=?", (sha, run_id))
        if head:
            conn.execute("UPDATE agent_runs SET head_sha=? WHERE id=?", (head, run_id))


def _verify_output(run_id: int) -> str:
    """What the check printed, as the run log kept it: head and tail."""
    with cursor() as conn:
        rows = conn.execute(
            "SELECT message FROM run_events WHERE run_id=? AND kind IN ('verify', 'setup') "
            "ORDER BY id", (run_id,)).fetchall()
    return "\n".join(r["message"] for r in rows
                     if not r["message"].startswith("running the repository"))


def report_failure(run_id: int, card_id: int | None, note: str,
                   check: bool = False) -> None:
    """Tell the issue why the run failed, so the next run starts from it.

    Before this, a failed check lived only in the run log, and the next
    Implement press sent the agent off to make the same mistake with no word of
    the first. The spec and the review already travel as issue comments; the
    failure travels the same road. Never raises: a report that could not be
    posted must not turn a closed run back into a stranded one.
    """
    if not card_id:
        return
    try:
        with cursor() as conn:
            card, repo, _ = _card_context(conn, card_id)
            if card is None or not card["issue_id"]:
                return
            run = conn.execute(
                """SELECT r.*, a.name AS agent_name FROM agent_runs r
                   JOIN agents a ON a.id = r.agent_id WHERE r.id=?""",
                (run_id,)).fetchone()
            if repo is None or run is None:
                return
            parts = []
            # The diagnosis first: it is the one line the next pass, human or
            # agent, needs before the rest.
            if run["fail_reason"]:
                parts.append(f"{run['fail_reason']} {run['fail_fix']}".strip())
            parts.append(note)
            if (run["summary"] or "").strip() and run["summary"].strip() != note:
                parts.append(run["summary"].strip())
            if check:
                out = _verify_output(run_id).strip()
                if out:
                    parts.append("```\n" + out[:12000] + "\n```")
            pipeline.report_to_issue(conn, repo, card, run,
                                     "## Check failed" if check else "## Run failed",
                                     "\n\n".join(parts))
    except Exception as exc:              # noqa: BLE001 - the run is already closed
        log_event(run_id, "error", f"could not report the failure on the issue: {exc}")


def salvage_review(run_id: int, card_id: int | None, summary: str) -> bool:
    """Post the verdict of a review that stopped before it could finish.

    A review's product is its words, and it writes them before it stops. When
    the CLI then exits on a budget of its own, the run is a failure but the
    verdict is not lost work — it is the only thing the card was waiting for.
    Posting it under the review's own heading is what puts it in front of the
    next implement pass, which reads the thread and would otherwise find
    nothing there but a sentence about an exit code.

    False when there is no verdict to keep, and the ordinary failure report
    should go instead. The run's status is untouched: it did fail.
    """
    if not card_id or not pipeline.review_verdict(summary or ""):
        return False
    try:
        with cursor() as conn:
            card, repo, _ = _card_context(conn, card_id)
            if card is None or repo is None or (card["stage"] or "") != "review":
                return False
            run = conn.execute(
                """SELECT r.*, a.name AS agent_name FROM agent_runs r
                   JOIN agents a ON a.id = r.agent_id WHERE r.id=?""",
                (run_id,)).fetchone()
            if run is None:
                return False
            heading = ("## Review — approved"
                       if pipeline.review_verdict(summary) == "approve"
                       else "## Review — changes requested")
            posted = pipeline.report_to_issue(conn, repo, card, run, heading)
    except Exception as exc:              # noqa: BLE001 - the run is already closed
        log_event(run_id, "error", f"could not post the review: {exc}")
        return False
    if posted:
        log_event(run_id, "system",
                  "the run stopped early, but its verdict was written and is "
                  "on the issue")
    return posted


def _force_fail(run_id: int, summary: str) -> None:
    """Last resort for closing a run when the normal path could not.

    A run left at 'running' is invisible forever: claim_next only ever takes
    'queued', so nothing in the system will look at it again and its card sits
    in Doing with no explanation. Closing it badly beats not closing it.
    """
    try:
        _finish(run_id, "failed", summary, None, "error",
                cause="gatekeep could not finish this run.",
                fix="Check the server log, then run again.")
    except Exception:                     # noqa: BLE001 - the database itself is unhappy
        try:
            # Same summary and finished_at as the normal path, so a run closed
            # this way is not a mystery row with blank fields in the UI.
            with cursor() as conn:
                conn.execute(
                    """UPDATE agent_runs SET status='failed', summary=?,
                              finished_at=?, verify_status='error'
                       WHERE id=?""", (summary[:4000], now(), run_id))
        except Exception:                 # noqa: BLE001 - nothing left to try
            print(f"[gatekeep] could not close run {run_id}: {summary}")


def execute(run: sqlite3.Row) -> None:
    """Run one claimed run to a terminal state, whatever happens.

    Everything real is in _execute and _execute_task; this exists so that no
    exception — including one raised by their own error handling — can return
    with the run still marked 'running'.
    """
    try:
        if run["kind"] == "task":
            _execute_task(run)
        else:
            _execute(run)
    except Exception as exc:              # noqa: BLE001 - reported onto the run
        _force_fail(run["id"], f"worker error: {exc}")


def _execute(run: sqlite3.Row) -> None:
    run_id = run["id"]
    branch = run["branch"] or f"agent/run-{run_id}"
    worktree = config.WORK_DIR / f"run-{run_id}"

    with cursor() as conn:
        repo = conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
            (run["repo_id"],)).fetchone()
    if repo is None:
        _finish(run_id, "failed", "run has no repository to work in", None,
                cause="This run has no repository to work in.",
                fix="Open the run from a card on a repository's board.")
        land_card(run_id, run["card_id"], branch, "backlog")
        return
    # Rule 6, checked where the branch is about to be written: whoever opened
    # the run named it, and the default branch may have changed since.
    if branch == repo["default_branch"]:
        _finish(run_id, "failed", f"a run never writes the default branch ({branch})", None,
                cause="This run was pointed at the default branch.",
                fix="Give the card a branch of its own, then run again.")
        land_card(run_id, run["card_id"], branch, "backlog")
        return

    # Whose Claude Code this spends, settled before anything is built: a run
    # that cannot start should say why on the card, not leave a worktree behind.
    try:
        account = run_account(run)
        problem = claudecode.readiness_problem(account) if account else None
    except AccountError as exc:
        account, problem = None, str(exc)
    if problem:
        log_event(run_id, "error", problem)
        _finish(run_id, "failed", problem, None,
                cause=_sentence(problem),
                fix="Sign in to Claude Code under Account, then run again.")
        land_card(run_id, run["card_id"], branch, "backlog")
        return
    away = account if account is not None and not hostaccount.is_self(account) else None

    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    # Start from the card's own branch when it already has one. `-B` resets the
    # branch to whatever it is given, so passing the default branch here would
    # throw away everything an earlier stage committed — the spec the plan agent
    # is supposed to read, and the plan the implement agent is supposed to
    # follow. A card's branch belongs to the card, not to one run.
    resumed = branch_exists(git_dir, branch)
    base = branch if resumed else repo["default_branch"]

    try:
        if worktree.exists():
            shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "add", "--force",
             "-B", branch, str(worktree), base],
            capture_output=True, text=True, check=True)
        log_event(run_id, "system",
                  f"worktree ready on {branch} "
                  + (f"(continuing from {branch})" if resumed
                     else f"(from {repo['default_branch']})"))
    except subprocess.CalledProcessError as exc:
        _finish(run_id, "failed",
                f"could not create a worktree: {exc.stderr.strip()[:400]}", None,
                cause="gatekeep could not create a worktree for this run.",
                fix="Check the repository on disk and the server log, then run again.")
        land_card(run_id, run["card_id"], branch, "backlog")
        return
    except OSError as exc:
        # A missing git binary raises FileNotFoundError, not CalledProcessError.
        _finish(run_id, "failed", f"could not create a worktree: {exc}", None,
                cause="gatekeep could not create a worktree for this run.",
                fix="Check that git is installed and the server log, then run again.")
        land_card(run_id, run["card_id"], branch, "backlog")
        return

    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET worktree=? WHERE id=?",
                     (str(worktree), run_id))

    policy = roles.policy_for_run(run)
    copy_name = f"run-{run_id}"
    prompt_name = f"{copy_name}.system-prompt"
    # What the commit is called. The prompt now opens with a "# Ticket" heading,
    # so its first line stopped being a usable subject the moment that envelope
    # arrived.
    subject = commit_subject(run)
    prompt_file: Path | None = None
    relay_file: Path | None = None
    relay_name = f"{copy_name}.mcp.json"
    code: int | None = None      # the CLI's, so the handler can report it if known
    stats: dict[str, Any] = {}
    app_proc: subprocess.Popen | None = None
    app_port: int | None = None
    app_log: Path | None = None
    try:
        workdir = worktree
        if away is not None:
            base_sha = worktree_head(worktree)
            workdir = Path(homecopy.prepare(away, git_dir, f"refs/heads/{base}",
                                            base_sha, copy_name, branch))
            log_event(run_id, "system", f"working copy ready in {away.name}'s home")
        if policy.get("system_prompt"):
            # Beside the worktree, never inside it: the run must not be able to
            # read or rewrite its own instructions.
            if away is not None:
                prompt_file = homecopy.write(away, prompt_name, policy["system_prompt"])
            else:
                prompt_file = config.WORK_DIR / prompt_name
                prompt_file.write_text(policy["system_prompt"], encoding="utf-8")

        setup_cmd = (repo["setup_cmd"] or "").strip()
        if setup_cmd:
            sstatus, scode = run_verify(run_id, workdir, setup_cmd, away, "setup")
            if sstatus != "passed":
                # 'error' for verify: the repository's check never ran, so it
                # has no verdict, and the card must not wear a red check badge
                # for a dependency that did not install.
                note = ("setup timed out" if sstatus == "timeout"
                        else "the setup command could not run" if sstatus == "error"
                        else f"setup failed (exit {scode})")
                _finish(run_id, "failed", f"{note} — the agent never started.",
                        None, "error", scode,
                        cause=f"The repository's setup command did not pass ({note}) "
                              "and the agent never started.",
                        fix="Fix the setup command under Agents, then run again.")
                report_failure(run_id, run["card_id"],
                               f"The repository's setup command did not pass: {note}. "
                               f"The agent never started.", check=True)
                land_card(run_id, run["card_id"], branch, "backlog")
                return

        if run["stage"] == "endpoints":
            # The head, running, is what this stage checks. A head that does
            # not start has failed the check the way a red suite has: the
            # verdict goes on the issue and the card goes back the same road.
            try:
                app_proc, app_port, app_log = boot_app(run_id, workdir, repo, away)
            except BootFailed as exc:
                log_event(run_id, "error", str(exc))
                record_check(run_id, run["card_id"], repo, git_dir,
                             worktree_head(worktree), "endpoints", "endpoints",
                             "failed", None, f"{exc}\n\n{exc.output}".strip())
                _finish(run_id, "failed", f"the app did not start: {exc}", None,
                        "failed", None, tell=False,
                        cause=_sentence(f"The app did not start for the endpoint check: {exc}"),
                        fix="Read what the app printed on the issue; the work is on the branch.")
                report_failure(run_id, run["card_id"],
                               f"The endpoint check could not start the app: {exc}\n\n"
                               "```\n" + exc.output[-6000:] + "\n```" if exc.output
                               else f"The endpoint check could not start the app: {exc}")
                hand_back(run_id, run["card_id"], branch, again=True)
                return

        if config.PROMPT_RELAY:
            # Beside the worktree like the system prompt, and readable only
            # as much as that is: the token in it asks, it never answers.
            token = secrets.token_urlsafe(24)
            with cursor() as conn:
                conn.execute("UPDATE agent_runs SET relay_token=? WHERE id=?",
                             (token, run_id))
            text = relay_config(run_id, token, app_port)
            if away is not None:
                relay_file = homecopy.write(away, relay_name, text)
            else:
                relay_file = config.WORK_DIR / relay_name
                relay_file.write_text(text, encoding="utf-8")

        sandbox: list[str] | None = None
        if away is None and config.RUN_SANDBOX:
            if not sandbox_usable():
                # Refused, never run open: the setting says sandboxed, and a
                # run that quietly was not is the wrong kind of surprise.
                note = "the run sandbox is on but bwrap is not usable on this host"
                log_event(run_id, "error", note)
                _finish(run_id, "failed", note, None, "error",
                        cause="The run sandbox is on but bwrap is not usable on this host.",
                        fix="Install bubblewrap or turn GATEKEEP_RUN_SANDBOX off, then run again.")
                land_card(run_id, run["card_id"], branch, "backlog")
                return
            sandbox = sandbox_argv(worktree, git_dir, [prompt_file, relay_file])
            log_event(run_id, "system",
                      "sandboxed: the worktree and ~/.claude are writable, the "
                      "toolchains and this repository readable, nothing else exists")

        code, summary, stats = run_cli(run_id, workdir, run["task"], policy,
                                       prompt_file, away, relay_file, sandbox)
        if away is not None:
            size = homecopy.bring_back(away, copy_name, base_sha, worktree)
            if size:
                log_event(run_id, "system",
                          f"brought {size} bytes of changes back from {away.name}")

        if code == EXIT_CANCELLED:
            # A person pressed Stop. Nothing about that is a failure, and the
            # partial work is committed so it can be looked at.
            _record_commit(run_id, commit_worktree(
                run_id, worktree, branch, subject, policy.get("write_scope", "code")),
                worktree_head(worktree))
            _finish(run_id, "cancelled", summary or "stopped", code, "skipped",
                    stats=stats)
            land_card(run_id, run["card_id"], branch, "backlog")
            return

        sha = commit_worktree(run_id, worktree, branch, subject,
                              policy.get("write_scope", "code"))
        head = worktree_head(worktree)
        _record_commit(run_id, sha, head)

        # From here every failure is one the next pass can act on, so the
        # report goes on the issue first and the card is handed back after:
        # a retried run reads the issue, and a person reads the same thing.
        if code in (EXIT_TIMEOUT, EXIT_TURNS, EXIT_STALLED):
            note = summary or f"agent stopped (exit {code})"
            _finish(run_id, "failed", note, code, "skipped", stats=stats, tell=False)
            report_failure(run_id, run["card_id"],
                           "The agent hit its time limit." if code == EXIT_TIMEOUT
                           else "The agent went silent and was stopped." if code == EXIT_STALLED
                           else "The agent hit its turn budget.")
            hand_back(run_id, run["card_id"], branch, again=True)
            return

        if code != 0:
            # An account that could not answer is not the card's failure and
            # not the agent's: the same run now would stop on the same
            # sentence, three seconds later, until the passes are gone. It
            # waits for a person, and it does not go on the issue — a quota
            # notice is not something the next agent should read as context.
            blocked = blocked_by_account(summary)
            _finish(run_id, "failed", summary or f"agent exited with code {code}",
                    code, stats=stats, tell=False)
            saved = False
            if not blocked:
                saved = salvage_review(run_id, run["card_id"], summary)
                if not saved:
                    report_failure(
                        run_id, run["card_id"],
                        f"The agent exited with code {code} before finishing.")
            # A review whose verdict was saved is not run again: the answer the
            # retry would go and buy is already on the issue, and buying it
            # twice is what the budget stopped the first one for.
            hand_back(run_id, run["card_id"], branch, again=not blocked and not saved)
            return

        # The checks come from the base branch's file, the saved command, or
        # an app's boot check (checks.plan): never from the branch under test.
        todo = checks.plan(repo, git_dir, repo["default_branch"])
        if not sha and not (todo and _branch_carries_work(git_dir, repo, run, branch)):
            _finish(run_id, "succeeded",
                    summary or "Agent finished without changing any files.",
                    code, "skipped", stats=stats)
            advance_card(run_id, run["card_id"], branch)
            return
        if not todo:
            # No gate on this repo. Review still means "the agent stopped here",
            # and verify_status records that honestly rather than implying a pass.
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, "skipped", stats=stats)
            advance_card(run_id, run["card_id"], branch)
            return

        vstatus, vcode, what = run_checks(run_id, workdir, todo, away, repo, git_dir,
                                          head, run["card_id"])
        if vstatus == "passed":
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, vstatus, vcode, stats)
            advance_card(run_id, run["card_id"], branch)
        else:
            note = ("verify timed out" if vstatus == "timeout"
                    else "the verify command could not run" if vstatus == "error"
                    else f"verify failed (exit {vcode})")
            if what and what != f"verify {vstatus}" + (f" (exit {vcode})" if vstatus == "failed" else ""):
                note = f"{note}: {what}"
            _finish(run_id, "failed", f"{note} — {branch} is still there to look at.",
                    code, vstatus, vcode, stats, tell=False)
            report_failure(run_id, run["card_id"],
                           f"The repository's check did not pass: {note}. "
                           f"The work is on `{branch}`.", check=True)
            # A failed check is the agent's to fix. A check that timed out or
            # could not start is the command's, and the same command would do
            # the same thing again.
            hand_back(run_id, run["card_id"], branch, again=vstatus == "failed")
    except Exception as exc:              # noqa: BLE001 - a raise here would strand the run
        # 'error', not 'failed': the worker broke, which is not the repo's check
        # returning a verdict. Conflating them would put a red "check failed"
        # badge on a card whose tests were never run.
        log_event(run_id, "error", f"worker error: {exc}")
        _finish(run_id, "failed", f"worker error: {exc}", code, "error",
                stats=stats, cause=_sentence(f"gatekeep could not finish this run: {exc}"),
                fix="Check the server log, then run again.")
        land_card(run_id, run["card_id"], branch, "backlog")
    finally:
        stop_app(run_id, app_proc, app_log)
        if away is not None:
            homecopy.cleanup(away, copy_name, prompt_name, relay_name)
        else:
            if prompt_file is not None:
                prompt_file.unlink(missing_ok=True)
            if relay_file is not None:
                relay_file.unlink(missing_ok=True)
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "remove",
                        "--force", str(worktree)],
                       capture_output=True, check=False)
        shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                       capture_output=True, check=False)


# --------------------------------------------------------------------------- #
# a standalone prompt — an automation's 'task' (rule 28)
# --------------------------------------------------------------------------- #

def _task_workspace(run_id: int, repo: sqlite3.Row | None, git_dir: Path | None,
                    access: str, branch: str, name: str,
                    away: HostAccount | None) -> tuple[Path, Path | None, str]:
    """Where one task run works. Returns (workdir, gatekeep's worktree, base sha).

    Three shapes, and which one it is was decided by a person when the
    automation was set up:

    * nothing to check out — no repository, or one with no commits yet: an
      empty directory, thrown away at the end;
    * `read` — a detached checkout of the default branch, so the run holds no
      ref it could move (rule 6, one step over);
    * `write` — a branch of its own, from the default branch.

    gatekeep keeps its own worktree for a `write` run even when the agent works
    in another account's home, because that is where the patch comes back to
    and where the write scope is applied (`homecopy`).
    """
    worktree = config.WORK_DIR / name
    if repo is None or git_dir is None:
        if away is not None:
            return Path(homecopy.empty(away, name)), None, ""
        shutil.rmtree(worktree, ignore_errors=True)
        worktree.mkdir(parents=True, exist_ok=True)
        return worktree, None, ""

    ref = f"refs/heads/{repo['default_branch']}"
    base_sha = gitcmd.run(git_dir, "rev-parse", ref).strip()
    if access == "write":
        shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "add", "--force",
             "-B", branch, str(worktree), repo["default_branch"]],
            capture_output=True, text=True, check=True)
        log_event(run_id, "system",
                  f"worktree ready on {branch} (from {repo['default_branch']})")
        if away is None:
            return worktree, worktree, base_sha
        return (Path(homecopy.prepare(away, git_dir, ref, base_sha, name, branch)),
                worktree, base_sha)

    if away is not None:
        copy = Path(homecopy.prepare(away, git_dir, ref, base_sha, name))
        log_event(run_id, "system", f"read-only copy ready in {away.name}'s home")
        return copy, None, base_sha
    shutil.rmtree(worktree, ignore_errors=True)
    subprocess.run(
        ["git", "--git-dir", str(git_dir), "worktree", "add", "--detach", "--force",
         str(worktree), repo["default_branch"]],
        capture_output=True, text=True, check=True)
    log_event(run_id, "system",
              f"checkout ready at {repo['default_branch']}, detached — "
              f"nothing written here is kept")
    return worktree, None, base_sha


def _execute_task(run: sqlite3.Row) -> None:
    """Run one standalone prompt to a terminal state.

    An automation's 'task': no card to land, often no repository, and judged by
    what it answers rather than by the branch it leaves. Everything that bounds
    a run from a board still bounds this one — the same claim, the same worker
    switch, the same role policy, the same permission relay, the same sandbox.
    What it may do with a repository is `access` in its policy snapshot, and a
    person set that when they set the automation up; nothing here widens it.
    """
    run_id = run["id"]
    policy = roles.policy_for_run(run)
    access = policy.get("access") or "none"
    name = f"task-{run_id}"
    branch = run["branch"] or ""

    repo = None
    if run["repo_id"] and access != "none":
        with cursor() as conn:
            repo = conn.execute(
                """SELECT r.*, u.username AS owner_name FROM repos r
                   JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
                (run["repo_id"],)).fetchone()
        if repo is None:
            _finish(run_id, "failed", "the repository this was set up for is gone",
                    None, cause="The repository this automation names is gone.",
                    fix="Point the automation at another one under Automations.")
            return

    try:
        account = run_account(run)
        problem = claudecode.readiness_problem(account) if account else None
    except AccountError as exc:
        account, problem = None, str(exc)
    if problem:
        log_event(run_id, "error", problem)
        _finish(run_id, "failed", problem, None, cause=_sentence(problem),
                fix="Sign in to Claude Code under Account, then run again.")
        return
    away = account if account is not None and not hostaccount.is_self(account) else None

    git_dir = (gitcmd.repo_path(repo["owner_name"], repo["name"])
               if repo is not None else None)
    if git_dir is not None and (not git_dir.exists() or gitcmd.is_empty(git_dir)):
        if access == "write":
            _finish(run_id, "failed", "this repository has no commits to branch from",
                    None,
                    cause="This repository has no commits, so there is no branch "
                          "to work on.",
                    fix="Push something to it first, or let the automation read only.")
            return
        # Nothing to check out is not an error for a reader: an empty
        # repository is a fact the prompt may well be asking about.
        repo, git_dir = None, None

    prompt_name, relay_name = f"{name}.system-prompt", f"{name}.mcp.json"
    prompt_file: Path | None = None
    relay_file: Path | None = None
    worktree: Path | None = None
    subject = commit_subject(run)
    code: int | None = None
    stats: dict[str, Any] = {}
    try:
        workdir, worktree, base_sha = _task_workspace(
            run_id, repo, git_dir, access, branch, name, away)
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET worktree=? WHERE id=?",
                         (str(worktree or workdir), run_id))

        if policy.get("system_prompt"):
            # Beside the working directory, never inside it: the run must not
            # be able to read or rewrite its own instructions.
            if away is not None:
                prompt_file = homecopy.write(away, prompt_name, policy["system_prompt"])
            else:
                prompt_file = config.WORK_DIR / prompt_name
                prompt_file.write_text(policy["system_prompt"], encoding="utf-8")
        if config.PROMPT_RELAY:
            token = secrets.token_urlsafe(24)
            with cursor() as conn:
                conn.execute("UPDATE agent_runs SET relay_token=? WHERE id=?",
                             (token, run_id))
            text = relay_config(run_id, token)
            if away is not None:
                relay_file = homecopy.write(away, relay_name, text)
            else:
                relay_file = config.WORK_DIR / relay_name
                relay_file.write_text(text, encoding="utf-8")

        sandbox: list[str] | None = None
        if away is None and config.RUN_SANDBOX:
            if not sandbox_usable():
                note = "the run sandbox is on but bwrap is not usable on this host"
                log_event(run_id, "error", note)
                _finish(run_id, "failed", note, None, "error",
                        cause="The run sandbox is on but bwrap is not usable on this host.",
                        fix="Install bubblewrap or turn GATEKEEP_RUN_SANDBOX off, then run again.")
                return
            sandbox = sandbox_argv(workdir, git_dir, [prompt_file, relay_file])
            log_event(run_id, "system",
                      "sandboxed: the working directory and ~/.claude are writable, "
                      "the toolchains readable, nothing else exists")

        code, answer, stats = run_cli(run_id, workdir, run["task"], policy,
                                      prompt_file, away, relay_file, sandbox)
        if away is not None and worktree is not None:
            size = homecopy.bring_back(away, name, base_sha, worktree)
            if size:
                log_event(run_id, "system",
                          f"brought {size} bytes of changes back from {away.name}")

        sha = None
        if worktree is not None:
            sha = commit_worktree(run_id, worktree, branch, subject,
                                  policy.get("write_scope", "code"))
            _record_commit(run_id, sha)

        if code == EXIT_CANCELLED:
            _finish(run_id, "cancelled", answer or "stopped", code, "skipped", stats=stats)
            return
        if code != 0:
            note = ("The automation hit its time limit." if code == EXIT_TIMEOUT
                    else "The automation went silent and was stopped." if code == EXIT_STALLED
                    else "The automation hit its turn budget." if code == EXIT_TURNS
                    else f"The agent exited with code {code} before finishing.")
            _finish(run_id, "failed", answer or f"agent exited with code {code}", code,
                    "skipped" if code in (EXIT_TIMEOUT, EXIT_TURNS, EXIT_STALLED) else "",
                    stats=stats, cause=note,
                    fix="Read the log below; the automation runs again on its next trigger.")
            return

        verify_status, vcode = "", None
        todo = checks.plan(repo, git_dir, repo["default_branch"]) \
            if repo is not None and git_dir is not None else []
        if sha and todo:
            verify_status, vcode, _ = run_checks(run_id, workdir, todo, away, repo,
                                                 git_dir, worktree_head(worktree))

        pull = None
        if sha and repo is not None:
            # The branch goes in front of a person the only way gatekeep has of
            # doing that. No card is filed for it: a task automation is a
            # prompt and an answer, and the board is not part of that (rule 28).
            with cursor() as conn:
                pull = pipeline.open_pull_for_run(
                    conn, repo, run, subject, _task_pull_body(run, answer, branch))
            if pull is not None:
                log_event(run_id, "system",
                          f"opened pull #{pull['number']} for {branch}")

        ending = []
        if sha:
            ending.append(f"Committed on `{branch}`"
                          + (f", pull #{pull['number']}" if pull is not None else ""))
        if verify_status:
            ending.append(f"the repository's check {verify_status}")
        summary = answer or "The agent finished without saying anything."
        if ending:
            summary = f"{summary}\n\n---\n\n{'; '.join(ending)}."
        _finish(run_id, "succeeded", summary, code, verify_status, vcode, stats)
    except (subprocess.CalledProcessError, OSError, homecopy.CopyError,
            gitcmd.GitError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        note = f"could not set this run up: {str(detail)[:400]}"
        log_event(run_id, "error", note)
        _finish(run_id, "failed", note, code, "error", stats=stats,
                cause=_sentence(f"gatekeep could not set this run up: {detail}"),
                fix="Check the repository on disk and the server log, then run again.")
    except Exception as exc:              # noqa: BLE001 - a raise here would strand the run
        log_event(run_id, "error", f"worker error: {exc}")
        _finish(run_id, "failed", f"worker error: {exc}", code, "error", stats=stats,
                cause=_sentence(f"gatekeep could not finish this run: {exc}"),
                fix="Check the server log, then run again.")
    finally:
        if away is not None:
            homecopy.cleanup(away, name, prompt_name, relay_name)
        else:
            if prompt_file is not None:
                prompt_file.unlink(missing_ok=True)
            if relay_file is not None:
                relay_file.unlink(missing_ok=True)
        if git_dir is not None:
            subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "remove",
                            "--force", str(config.WORK_DIR / name)],
                           capture_output=True, check=False)
        shutil.rmtree(config.WORK_DIR / name, ignore_errors=True)
        if git_dir is not None:
            subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                           capture_output=True, check=False)


def _task_pull_body(run: sqlite3.Row, answer: str, branch: str) -> str:
    """What a person reads on a pull an automation left. The agent's own words,
    labelled as the agent's, under gatekeep's one line of provenance."""
    lines = [f"Opened by an automation, from run #{run['id']}.", ""]
    if answer.strip():
        lines += ["---", "", "**The agent reported:**", "", answer.strip(), ""]
    lines.append(f"From branch `{branch}`.")
    return "\n".join(lines)

# --------------------------------------------------------------------------- #
# a queued check batch — the checks with no run behind them
# --------------------------------------------------------------------------- #

def _owner_account(repo: sqlite3.Row) -> HostAccount | None:
    """Whose authority a check runs with when nobody's run asked for it: the
    repository owner's (rule 19). None under password auth."""
    if not config.system_auth():
        return None
    with cursor() as conn:
        row = conn.execute("SELECT username, os_user FROM users WHERE id=?",
                           (repo["owner_id"],)).fetchone()
    account = hostaccount.lookup(row["os_user"]) if row and row["os_user"] else None
    if account is None:
        raise AccountError(f"{row['username'] if row else 'the owner'} is not linked "
                           "to an account on this server")
    return account


def execute_batch(rows: list[sqlite3.Row]) -> None:
    """Run one queued batch to its rows' terminal states. No CLI, no commit,
    no branch: a detached worktree of the head, the owner's setup command,
    then every check in the batch, and the worktree removed. Every row ends
    with a verdict, whatever happens, so a pull never waits on a check that
    nobody will finish."""
    if not rows:
        return
    batch = rows[0]["batch"]
    with cursor() as conn:
        repo = conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
            (rows[0]["repo_id"],)).fetchone()
    if repo is None:
        for row in rows:
            checks.finish_row(row["id"], "error", None, "the repository is gone")
        return
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    head = rows[0]["head_sha"]
    name = f"check-{batch}"
    worktree = config.WORK_DIR / name
    away: HostAccount | None = None
    try:
        account = _owner_account(repo)
        away = account if account is not None and not hostaccount.is_self(account) else None
        shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "add", "--detach", "--force",
             str(worktree), head],
            capture_output=True, text=True, check=True)
        workdir = worktree
        if away is not None:
            workdir = Path(homecopy.prepare(away, git_dir, head, head, name))
        setup_cmd = (repo["setup_cmd"] or "").strip()
        if setup_cmd:
            sstatus, scode = run_verify(None, workdir, setup_cmd, away, "setup")
            if sstatus != "passed":
                for row in rows:
                    checks.finish_row(row["id"], "error", scode,
                                      f"the setup command did not pass ({sstatus})")
                return
        for row in rows:
            if row["output"] and not row["command"]:
                # A checks file that could not be read, queued as its own
                # erroring check (checks.file_checks).
                checks.finish_row(row["id"], "error", None, row["output"])
                continue
            sink: list[str] = []
            status, code = run_verify(None, workdir, row["command"], away,
                                      sink=sink, timeout=row["timeout"] or None,
                                      name=row["name"])
            checks.finish_row(row["id"], status, code, "".join(sink))
    except (subprocess.CalledProcessError, OSError, homecopy.CopyError,
            AccountError, gitcmd.GitError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        for row in rows:
            checks.finish_row(row["id"], "error", None,
                              f"gatekeep could not set the check up: {str(detail)[:400]}")
    except Exception as exc:              # noqa: BLE001 - every row must end somewhere
        for row in rows:
            checks.finish_row(row["id"], "error", None, f"worker error: {exc}")
    finally:
        with cursor() as conn:
            # A row still 'running' here is one the loop above never reached.
            conn.execute(
                """UPDATE checks SET status='error', output='the batch stopped early',
                          finished_at=? WHERE batch=? AND status IN ('queued','running')""",
                (now(), batch))
        if away is not None:
            homecopy.cleanup(away, name)
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "remove",
                        "--force", str(worktree)], capture_output=True, check=False)
        shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                       capture_output=True, check=False)


# --------------------------------------------------------------------------- #
# loop
# --------------------------------------------------------------------------- #

def reconcile_orphans() -> int:
    """Close runs left 'running' by a worker process that died.

    Nothing else ever will: `claim_next` only takes 'queued', so an orphan is
    invisible forever and its card sits in Doing with no explanation. This is
    not hypothetical — `deploy/gatekeep.service` carries `Restart=on-failure`, so a
    crash-restart cycle strands whatever was in flight.

    Only safe at startup, and only because gatekeep runs one worker: if this
    process is just starting, nothing can be holding a 'running' run.
    """
    with cursor() as conn:
        rows = conn.execute(
            "SELECT id, card_id, branch FROM agent_runs WHERE status='running'"
        ).fetchall()
        # A batch left 'running' is the same orphan with no card to park: its
        # rows get a verdict so the pull stops waiting on it.
        conn.execute(
            """UPDATE checks SET status='error', finished_at=?,
                      output='the worker stopped before this check finished'
               WHERE status='running'""", (now(),))
    note = "the worker stopped before this run finished"
    for row in rows:
        log_event(row["id"], "error", note)
        _finish(row["id"], "failed", note, None, "error",
                cause="The worker stopped before this run finished.",
                fix="Run again; the branch is kept.")
        land_card(row["id"], row["card_id"], row["branch"] or "", "hold")
    if rows:
        print(f"[gatekeep] reconciled {len(rows)} run(s) orphaned by a restart")
    return len(rows)


class Worker:
    """A daemon thread polling for queued runs.

    At most `WORKER_SLOTS` running overall and `REPO_SLOTS` per repository,
    and never two on the same branch or the same card; only this thread
    claims, so the check and the claim cannot interleave.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._live: list[threading.Thread] = []

    def start(self) -> None:
        if self._thread is not None:
            return
        reconcile_orphans()
        self._thread = threading.Thread(target=self._loop, name="gatekeep-worker",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        print(f"[gatekeep] worker thread up — {config.AGENT_CLI}, "
              f"permission-mode {config.PERMISSION_MODE}, "
              f"{config.WORKER_SLOTS} slot(s)")
        while not self._stop.is_set():
            try:
                self._live = [t for t in self._live if t.is_alive()]
                # Off means: claim nothing. A run already executing is not
                # interrupted by the switch; only new claims stop.
                if not enabled() or len(self._live) >= config.WORKER_SLOTS:
                    self._stop.wait(config.WORKER_POLL_SECONDS)
                    continue
                run = claim_next()
                if run is None:
                    # A check batch takes a slot like a run, after every run
                    # that is waiting: a push's re-check never delays work.
                    batch = checks.claim_batch()
                    if not batch:
                        self._stop.wait(config.WORKER_POLL_SECONDS)
                        continue
                    thread = threading.Thread(target=execute_batch, args=(batch,),
                                              name=f"gatekeep-{batch[0]['batch']}",
                                              daemon=True)
                else:
                    thread = threading.Thread(target=execute, args=(run,),
                                              name=f"gatekeep-run-{run['id']}", daemon=True)
                thread.start()
                self._live.append(thread)
                # No wait here: with a free slot left, the next claim is now.
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] worker error: {exc}")
                self._stop.wait(config.WORKER_POLL_SECONDS)
