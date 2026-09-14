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
  for a person. See ``advance_card``.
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

from . import (claudecode, config, gitcmd, homecopy, hostaccount, notify, pipeline,
               prompts, relay, roles, transcript)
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
        "queued": queued,
        # 'on' only when a run would actually get one: the setting and a
        # working bwrap. 'refusing' is the setting without the binary.
        "sandbox": ("on" if sandbox_usable() else "refusing") if config.RUN_SANDBOX else "off",
    }

# Stripped before the CLI starts: these would switch it off subscription auth.
BANNED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


def log_event(run_id: int, kind: str, message: str) -> None:
    with cursor() as conn:
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), kind, message[:8000]))


def _finish(run_id: int, status: str, summary: str, exit_code: int | None,
            verify_status: str = "", verify_exit_code: int | None = None,
            stats: dict[str, Any] | None = None) -> None:
    """Close a run. `exit_code` stays the CLI's; verify reports separately.

    Unreported stats stay NULL rather than becoming zero: "this run did not say
    what it cost" and "this run cost nothing" are different facts, and a report
    that conflates them understates the bill.
    """
    stats = stats or {}
    with cursor() as conn:
        # The relay's token dies with the run, and a question nobody answered
        # is closed as denied so no button on the page outlives it.
        prompts.expire(conn, run_id, why="the run ended")
        conn.execute("UPDATE agent_runs SET relay_token='' WHERE id=?", (run_id,))
        conn.execute(
            """UPDATE agent_runs SET status=?, summary=?, exit_code=?, finished_at=?,
                      verify_status=?, verify_exit_code=?, cost_usd=?, num_turns=?,
                      input_tokens=?, output_tokens=?, duration_ms=?,
                      cache_read_tokens=?, cache_write_tokens=?
               WHERE id=?""",
            (status, summary[:20000], exit_code, now(),
             verify_status, verify_exit_code,
             stats.get("cost_usd"), stats.get("num_turns"),
             stats.get("input_tokens"), stats.get("output_tokens"),
             stats.get("duration_ms"), stats.get("cache_read_tokens"),
             stats.get("cache_write_tokens"), run_id))
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), "status", f"run {status}"))
        # A failure is told here, whatever path led to it. A success with a card
        # is told by advance_card, which knows whether a person is next or
        # another stage is; one without a card has nobody else to tell.
        if status == "failed":
            notify.emit(conn, "failed", run_id)
        elif status == "succeeded":
            card = conn.execute("SELECT card_id FROM agent_runs WHERE id=?",
                                (run_id,)).fetchone()
            if card is not None and not card["card_id"]:
                notify.emit(conn, "review", run_id)


def claim_next() -> sqlite3.Row | None:
    """Atomically take one queued run. The WHERE clause is the lock.

    Highest priority first, then oldest. A repository with a run already
    going is skipped, whatever the slots say: two runs in one repository at
    once would race on the same branch and the same verify command.
    """
    with cursor() as conn:
        row = conn.execute(
            """SELECT r.*, a.name AS agent_name, a.model AS agent_model
               FROM agent_runs r JOIN agents a ON a.id = r.agent_id
               WHERE r.status = 'queued'
                 AND (r.repo_id IS NULL OR r.repo_id NOT IN
                      (SELECT repo_id FROM agent_runs
                       WHERE status = 'running' AND repo_id IS NOT NULL))
               ORDER BY r.priority DESC, r.id LIMIT 1""").fetchone()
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
    return {
        "cost_usd": ev.get("total_cost_usd"),
        "num_turns": ev.get("num_turns"),
        "duration_ms": ev.get("duration_ms"),
        "input_tokens": inp or None,
        "output_tokens": out if isinstance(out, int) else None,
        "cache_read_tokens": read if isinstance(read, int) else None,
        "cache_write_tokens": wrote if isinstance(wrote, int) else None,
    }


def is_turn(raw: str) -> bool:
    """One top-level assistant turn, for the worker's own turn budget.

    The CLI has no --max-turns, so this is counted here. It counts top-level
    turns only, which is the other reason every shipped role denies Task: a
    subagent's turns would never reach this loop.
    """
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return False
    return (isinstance(ev, dict) and ev.get("type") == "assistant"
            and bool((ev.get("message") or {}).get("content")))


def final_text(raw: str) -> str | None:
    """The CLI's own summary line, used as the run summary."""
    try:
        ev = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if isinstance(ev, dict) and ev.get("type") == "result":
        text = ev.get("result")
        return text.strip() if isinstance(text, str) and text.strip() else None
    return None


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #

def git_identity() -> dict[str, str]:
    return {"GIT_AUTHOR_NAME": config.AGENT_GIT_NAME,
            "GIT_AUTHOR_EMAIL": config.AGENT_GIT_EMAIL,
            "GIT_COMMITTER_NAME": config.AGENT_GIT_NAME,
            "GIT_COMMITTER_EMAIL": config.AGENT_GIT_EMAIL}


def agent_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in BANNED_ENV}
    # Where Anthropic's installer puts the CLI. A service manager's PATH rarely
    # has it, and "installed" on the account page should mean runs can find it.
    local_bin = os.path.expanduser("~/.local/bin")
    path = env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    if local_bin not in path.split(":"):
        env["PATH"] = f"{path}:{local_bin}"
    env.update(git_identity())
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


def relay_config(run_id: int, token: str) -> str:
    """The one MCP server a run gets: gatekeep's own relay, as source on the
    command line the way hostside travels, under the system interpreter so
    another account can run it. The URL is loopback, which is the only
    address gatekeep binds."""
    source = Path(relay.__file__).read_text(encoding="utf-8")
    return json.dumps({"mcpServers": {relay.SERVER_NAME: {
        "command": config.HOST_PYTHON,
        "args": ["-I", "-c", source],
        "env": {"GATEKEEP_RELAY_URL": f"http://{config.HOST}:{config.PORT}",
                "GATEKEEP_RELAY_RUN": str(run_id),
                "GATEKEEP_RELAY_TOKEN": token,
                "GATEKEEP_RELAY_WAIT": str(config.PROMPT_SECONDS)},
    }}})


def sandbox_argv(worktree: Path, git_dir: Path, files: list[Path]) -> list[str]:
    """The bwrap invocation a same-account run executes under.

    On top of `preview.bwrap_base` (system toolchains read-only, fresh /proc,
    /dev and /tmp, nothing else from /), a run needs four more things and gets
    exactly those:

    * a home that is *this* account's path but empty, with `~/.claude` and
      `~/.claude.json` bound writable — the CLI's login and state — and the
      CLI itself readable wherever it is installed;
    * the run's own repository: the bare repo read-only, so git inside the
      worktree can read history, and its `worktrees/<run>` entry writable,
      because git keeps the checkout's index and HEAD there;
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
           "--permission-mode", config.PERMISSION_MODE,
           "--strict-mcp-config",              # no connected accounts
           "--setting-sources", "project",     # no user plugins
           "--disable-slash-commands"]         # no user skills
    if policy.get("model"):
        cmd += ["--model", policy["model"]]
    if policy.get("effort"):
        cmd += ["--effort", policy["effort"]]
    if prompt_file is not None and policy.get("system_prompt"):
        # A file, not argv: instructions run to hundreds of lines and argv has a
        # limit that would truncate them without saying so.
        cmd += ["--append-system-prompt-file", str(prompt_file)]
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
    return cmd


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
    bits = [f"--permission-mode {config.PERMISSION_MODE}"]
    if mcp_config is not None:
        bits.append("--permission-prompt-tool (asks you)")
    if policy.get("slug"):
        bits.append(f"--role {policy['slug']}")
    if policy.get("model"):
        bits.append(f"--model {policy['model']}")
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
                                     timeout=timeout + 60, extra_env=git_identity())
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
    turns = 0
    budget = policy.get("max_turns") or 0
    deadline = time.time() + timeout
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
                line = line.strip()
                if line:
                    kept.write(line)
                    found = summarize_line(line)
                    if found:
                        log_event(run_id, found[0], found[1])
                    text = final_text(line)
                    if text:
                        summary = text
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
    return code, summary, stats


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


def run_verify(run_id: int, worktree: Path, command: str,
               account: HostAccount | None = None,
               label: str = "verify") -> tuple[str, int | None]:
    """Run the repo's own check inside the worktree. Returns (status, exit_code).

    ``shell=True`` so a repo declares what someone would actually type, and
    ``start_new_session`` so a timeout can kill the whole group — killing the
    shell alone would orphan the test run still holding the worktree.

    `label` is the event kind: 'verify' after the agent, 'setup' before it.
    The setup command is the same thing run at the other end of the run, so
    it is the same code.
    """
    # The command itself is not echoed: run_events is readable by any token the
    # owner minted, and access.repo_json deliberately keeps it owner-only.
    log_event(run_id, label, f"running the repository's {label} command")
    if account is not None:
        return _verify_as(run_id, worktree, command, account, label)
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
        out, _ = proc.communicate(timeout=config.VERIFY_TIMEOUT_SECONDS)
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
        log_event(run_id, "error",
                  f"{label} timed out after {config.VERIFY_TIMEOUT_SECONDS}s")
        return "timeout", 124

    code = proc.returncode
    _log_output(run_id, out, label)
    if code == 0:
        log_event(run_id, label, f"{label} passed")
        return "passed", 0
    log_event(run_id, "error", f"{label} failed (exit {code})")
    return "failed", code


def _verify_as(run_id: int, copy: Path, command: str,
               account: HostAccount, label: str = "verify") -> tuple[str, int | None]:
    """The verify command, as the run's account, in its copy.

    Its copy and not gatekeep's worktree: the command is what the repository says
    checks it, and a run that belongs to an account is checked with that
    account's authority, not gatekeep's.
    """
    try:
        # No git identity here either: the check is the repository's, and it
        # decides who its own commits are by.
        proc = hostaccount.popen(account, ["/bin/sh", "-c", command], cwd=str(copy),
                                 timeout=config.VERIFY_TIMEOUT_SECONDS,
                                 merge_stderr=True)
    except OSError as exc:
        log_event(run_id, "error", f"could not start the {label} command: {exc}")
        return "error", None
    chunks: list[str] = []
    reader = threading.Thread(target=_pump, daemon=True,
                              args=(proc.stdout, chunks.append))
    reader.start()
    started = time.time()
    try:
        code = proc.wait(timeout=config.VERIFY_TIMEOUT_SECONDS + 60)
    except subprocess.TimeoutExpired:
        code = None
    timed_out = code is None or time.time() - started >= config.VERIFY_TIMEOUT_SECONDS
    hostaccount.release(proc)
    reader.join(timeout=10)
    _log_output(run_id, "".join(chunks), label)
    if timed_out:
        log_event(run_id, "error",
                  f"{label} timed out after {config.VERIFY_TIMEOUT_SECONDS}s")
        return "timeout", 124
    if code == 0:
        log_event(run_id, label, f"{label} passed")
        return "passed", 0
    log_event(run_id, "error", f"{label} failed (exit {code})")
    return "failed", code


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


def advance_card(run_id: int, card_id: int | None, branch: str) -> None:
    """Land a successful run's card by the stage it was sent to.

    spec       -> the spec is posted on the issue; the card returns to Backlog
                  for the person to send on. Nothing was committed and no pull
                  is opened: a plan is not a code change.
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
    note = ""
    with cursor() as conn:
        card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        if card is None:
            return
        repo = conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN boards b ON b.repo_id = r.id
               JOIN users u ON u.id = r.owner_id
               WHERE b.id=?""", (card["board_id"],)).fetchone()
        board = conn.execute("SELECT * FROM boards WHERE id=?",
                             (card["board_id"],)).fetchone()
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
            pipeline.land(conn, card_id, "backlog", branch)
            note = ("spec posted on the issue" if posted
                    else "spec finished — no linked issue to post it on")
        elif stage == "implement":
            reviewer = pipeline.stage_agent(board, "review")
            stalled = False
            if reviewer:
                try:
                    handed = pipeline.dispatch_stage(
                        conn, repo, board, card, "review",
                        pipeline.system_actor(repo["owner_id"]), reviewer, branch)
                except pipeline.BudgetExceeded as exc:
                    # Not a pull without a review: the branch waits in Backlog
                    # until a person raises the budget or opens the pull by hand.
                    log_event(run_id, "error", f"could not hand on to review: {exc}")
                    pipeline.land(conn, card_id, "backlog", branch)
                    note = "the monthly budget is spent — review not run, waiting for you"
                    stalled = True
                except ValueError as exc:
                    log_event(run_id, "error", f"could not hand on to review: {exc}")
            if handed is None and not stalled:
                pull = pipeline.open_pull_for_card(conn, repo, card, finished)
                pipeline.land(conn, card_id, "review", branch)
                note = "no reviewer set — waiting for you"
            else:
                audit(conn, pipeline.system_actor(repo["owner_id"]),
                      "card.autodispatch", repo["id"],
                      f"#{card['number']} -> run #{handed['id']} (review)")
        elif stage == "review":
            verdict = pipeline.review_verdict(finished["summary"] or "")
            head = {"approve": "## Review — approved",
                    "changes": "## Review — changes requested"}.get(
                        verdict, "## Review — no verdict given")
            pipeline.report_to_issue(conn, repo, card, finished, head)
            if verdict == "approve":
                implemented = _last_run(conn, card_id, "implement") or finished
                pull = pipeline.open_pull_for_card(conn, repo, card, implemented,
                                                   review=finished)
                pipeline.land(conn, card_id, "review", branch)
                note = "approved by the reviewer"
            else:
                pipeline.land(conn, card_id, "backlog", branch)
                note = ("the reviewer asked for changes" if verdict == "changes"
                        else "the review gave no verdict — back in Backlog")
        else:
            pipeline.land(conn, card_id, "review", branch)
            note = ""

    if pull is not None:
        log_event(run_id, "pull", f"opened pull #{pull['number']} for {branch}")
    if handed is not None:
        log_event(run_id, "system", f"handed on to review as run #{handed['id']}")
    else:
        _needs_eyes(run_id, note)


def _last_run(conn: sqlite3.Connection, card_id: int,
              stage: str) -> sqlite3.Row | None:
    """The newest successful run of a stage on this card. The pull is opened
    for the implementer's work, so it is the implementer's summary and check
    that the pull reports, not the reviewer's."""
    return conn.execute(
        """SELECT r.*, a.name AS agent_name FROM agent_runs r
           JOIN agents a ON a.id = r.agent_id
           WHERE r.card_id=? AND r.status='succeeded' AND r.stage=?
           ORDER BY r.id DESC LIMIT 1""", (card_id, stage)).fetchone()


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


def _record_commit(run_id: int, sha: str | None) -> None:
    if sha:
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET commit_sha=? WHERE id=?", (sha, run_id))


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
            card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if card is None or not card["issue_id"]:
                return
            repo = conn.execute(
                """SELECT r.*, u.username AS owner_name FROM repos r
                   JOIN boards b ON b.repo_id = r.id
                   JOIN users u ON u.id = r.owner_id WHERE b.id=?""",
                (card["board_id"],)).fetchone()
            run = conn.execute(
                """SELECT r.*, a.name AS agent_name FROM agent_runs r
                   JOIN agents a ON a.id = r.agent_id WHERE r.id=?""",
                (run_id,)).fetchone()
            if repo is None or run is None:
                return
            parts = [note]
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


def _force_fail(run_id: int, summary: str) -> None:
    """Last resort for closing a run when the normal path could not.

    A run left at 'running' is invisible forever: claim_next only ever takes
    'queued', so nothing in the system will look at it again and its card sits
    in Doing with no explanation. Closing it badly beats not closing it.
    """
    try:
        _finish(run_id, "failed", summary, None, "error")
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

    Everything real is in _execute; this exists so that no exception — including
    one raised by _execute's own error handling — can return with the run still
    marked 'running'.
    """
    try:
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
        _finish(run_id, "failed", "run has no repository to work in", None)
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
        _finish(run_id, "failed", problem, None)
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
                f"could not create a worktree: {exc.stderr.strip()[:400]}", None)
        return
    except OSError as exc:
        # A missing git binary raises FileNotFoundError, not CalledProcessError.
        _finish(run_id, "failed", f"could not create a worktree: {exc}", None)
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
    try:
        workdir = worktree
        if away is not None:
            base_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(worktree),
                                      capture_output=True, text=True,
                                      check=True).stdout.strip()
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

        if config.PROMPT_RELAY:
            # Beside the worktree like the system prompt, and readable only
            # as much as that is: the token in it asks, it never answers.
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
                        None, "error", scode)
                report_failure(run_id, run["card_id"],
                               f"The repository's setup command did not pass: {note}. "
                               f"The agent never started.", check=True)
                land_card(run_id, run["card_id"], branch, "backlog")
                return

        sandbox: list[str] | None = None
        if away is None and config.RUN_SANDBOX:
            if not sandbox_usable():
                # Refused, never run open: the setting says sandboxed, and a
                # run that quietly was not is the wrong kind of surprise.
                note = "the run sandbox is on but bwrap is not usable on this host"
                log_event(run_id, "error", note)
                _finish(run_id, "failed", note, None, "error")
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
                run_id, worktree, branch, subject, policy.get("write_scope", "code")))
            _finish(run_id, "cancelled", summary or "stopped", code, "skipped",
                    stats=stats)
            land_card(run_id, run["card_id"], branch, "backlog")
            return

        sha = commit_worktree(run_id, worktree, branch, subject,
                              policy.get("write_scope", "code"))
        _record_commit(run_id, sha)

        if code in (EXIT_TIMEOUT, EXIT_TURNS):
            note = summary or f"agent stopped (exit {code})"
            _finish(run_id, "failed", note, code, "skipped", stats=stats)
            report_failure(run_id, run["card_id"],
                           "The agent hit its time limit." if code == EXIT_TIMEOUT
                           else "The agent hit its turn budget.")
            land_card(run_id, run["card_id"], branch, "backlog")
            return

        if code != 0:
            _finish(run_id, "failed", summary or f"agent exited with code {code}",
                    code, stats=stats)
            report_failure(run_id, run["card_id"],
                           f"The agent exited with code {code} before finishing.")
            land_card(run_id, run["card_id"], branch, "backlog")
            return

        verify_cmd = (repo["verify_cmd"] or "").strip()
        if not sha:
            _finish(run_id, "succeeded",
                    summary or "Agent finished without changing any files.",
                    code, "skipped", stats=stats)
            advance_card(run_id, run["card_id"], branch)
            return
        if not verify_cmd:
            # No gate on this repo. Review still means "the agent stopped here",
            # and verify_status records that honestly rather than implying a pass.
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, "skipped", stats=stats)
            advance_card(run_id, run["card_id"], branch)
            return

        vstatus, vcode = run_verify(run_id, workdir, verify_cmd, away)
        if vstatus == "passed":
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, vstatus, vcode, stats)
            advance_card(run_id, run["card_id"], branch)
        else:
            note = ("verify timed out" if vstatus == "timeout"
                    else "the verify command could not run" if vstatus == "error"
                    else f"verify failed (exit {vcode})")
            _finish(run_id, "failed", f"{note} — {branch} is still there to look at.",
                    code, vstatus, vcode, stats)
            report_failure(run_id, run["card_id"],
                           f"The repository's check did not pass: {note}. "
                           f"The work is on `{branch}`.", check=True)
            land_card(run_id, run["card_id"], branch, "backlog")
    except Exception as exc:              # noqa: BLE001 - a raise here would strand the run
        # 'error', not 'failed': the worker broke, which is not the repo's check
        # returning a verdict. Conflating them would put a red "check failed"
        # badge on a card whose tests were never run.
        log_event(run_id, "error", f"worker error: {exc}")
        _finish(run_id, "failed", f"worker error: {exc}", code, "error",
                stats=stats)
        land_card(run_id, run["card_id"], branch, "backlog")
    finally:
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
    note = "the worker stopped before this run finished"
    for row in rows:
        log_event(row["id"], "error", note)
        _finish(row["id"], "failed", note, None, "error")
        land_card(row["id"], row["card_id"], row["branch"] or "", "hold")
    if rows:
        print(f"[gatekeep] reconciled {len(rows)} run(s) orphaned by a restart")
    return len(rows)


class Worker:
    """A daemon thread polling for queued runs.

    One run at a time by default. `WORKER_SLOTS` raises that, and `claim_next`
    still never takes a second run in a repository that has one going; only
    this thread claims, so the check and the claim cannot interleave.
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
                    self._stop.wait(config.WORKER_POLL_SECONDS)
                    continue
                thread = threading.Thread(target=execute, args=(run,),
                                          name=f"gatekeep-run-{run['id']}", daemon=True)
                thread.start()
                self._live.append(thread)
                # No wait here: with a free slot left, the next claim is now.
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] worker error: {exc}")
                self._stop.wait(config.WORKER_POLL_SECONDS)
