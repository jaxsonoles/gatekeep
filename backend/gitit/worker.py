"""Runs approved agent runs against a disposable git worktree.

The loop is deliberately small and boring:

    queued run -> claim it -> build a worktree off the bare repo
               -> drive the coding-agent CLI inside that worktree
               -> commit whatever it changed onto the run's branch
               -> run the repo's own check against it
               -> move the card to review if it passed, tear the worktree down

Three rules shape everything here:

* **The worktree is the blast radius.** The agent's cwd is a throwaway checkout
  under ``data/work/``. It never sees the bare repo, the database, or any other
  project on the machine. Commits land on the run's own branch, never on a
  default branch, and nothing is ever force-pushed.
* **Subscription auth only, never an API key.** The CLI is invoked with
  ``ANTHROPIC_API_KEY`` and friends stripped from the environment, so it uses
  the logged-in subscription and a stray exported key cannot start billing.
  The verify command gets the same stripped environment.
* **Finishing the agent is not finishing the run.** A card only reaches review
  if the repo's own ``verify_cmd`` passed against the commit. Exit code zero
  from the CLI means the agent stopped, not that the code works.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import config, gitcmd, roles
from .db import cursor, now

TERMINAL = ("succeeded", "failed", "denied", "cancelled")

# Stripped before the CLI starts: these would switch it off subscription auth.
BANNED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
              "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


def log_event(run_id: int, kind: str, message: str) -> None:
    with cursor() as conn:
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), kind, message[:8000]))


def _finish(run_id: int, status: str, summary: str, exit_code: int | None,
            verify_status: str = "", verify_exit_code: int | None = None) -> None:
    """Close a run. `exit_code` stays the CLI's; verify reports separately."""
    with cursor() as conn:
        conn.execute(
            """UPDATE agent_runs SET status=?, summary=?, exit_code=?, finished_at=?,
                      verify_status=?, verify_exit_code=?
               WHERE id=?""",
            (status, summary[:4000], exit_code, now(),
             verify_status, verify_exit_code, run_id))
        conn.execute(
            "INSERT INTO run_events (run_id, ts, kind, message) VALUES (?,?,?,?)",
            (run_id, now(), "status", f"run {status}"))


def claim_next() -> sqlite3.Row | None:
    """Atomically take one queued run. The WHERE clause is the lock."""
    with cursor() as conn:
        row = conn.execute(
            """SELECT r.*, a.name AS agent_name, a.model AS agent_model
               FROM agent_runs r JOIN agents a ON a.id = r.agent_id
               WHERE r.status = 'queued' ORDER BY r.id LIMIT 1""").fetchone()
        if row is None:
            return None
        changed = conn.execute(
            """UPDATE agent_runs SET status='running', started_at=COALESCE(started_at,?)
               WHERE id=? AND status='queued'""", (now(), row["id"])).rowcount
        if not changed:
            return None          # someone else got there first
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

def agent_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in BANNED_ENV}
    env["GIT_AUTHOR_NAME"] = config.AGENT_GIT_NAME
    env["GIT_AUTHOR_EMAIL"] = config.AGENT_GIT_EMAIL
    env["GIT_COMMITTER_NAME"] = config.AGENT_GIT_NAME
    env["GIT_COMMITTER_EMAIL"] = config.AGENT_GIT_EMAIL
    return env


def build_command(task: str, policy: dict[str, Any],
                  prompt_file: Path | None = None) -> list[str]:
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


def run_cli(run_id: int, worktree: Path, task: str,
            policy: dict[str, Any], prompt_file: Path | None = None) -> tuple[int, str]:
    """Drive the CLI, streaming its output into run_events. Returns (code, summary)."""
    cmd = build_command(task, policy, prompt_file)
    bits = [f"--permission-mode {config.PERMISSION_MODE}"]
    if policy.get("slug"):
        bits.append(f"--role {policy['slug']}")
    if policy.get("model"):
        bits.append(f"--model {policy['model']}")
    if policy.get("max_budget_usd"):
        bits.append(f"--max-budget-usd {policy['max_budget_usd']}")
    log_event(run_id, "system", f"$ {config.AGENT_CLI} -p … " + " ".join(bits))
    proc = subprocess.Popen(
        cmd, cwd=str(worktree), env=agent_env(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        errors="replace", bufsize=1)

    summary = ""
    timeout = policy.get("timeout_seconds") or config.RUN_TIMEOUT_SECONDS
    deadline = time.time() + timeout
    try:
        for line in proc.stdout or []:
            line = line.strip()
            if not line:
                continue
            found = summarize_line(line)
            if found:
                log_event(run_id, found[0], found[1])
            text = final_text(line)
            if text:
                summary = text
            if time.time() > deadline:
                proc.kill()
                log_event(run_id, "error", f"timed out after {timeout}s")
                return 124, summary or "timed out"
        code = proc.wait(timeout=60)
    except Exception as exc:                      # noqa: BLE001 - reported to the run
        proc.kill()
        log_event(run_id, "error", f"worker error: {exc}")
        return 1, str(exc)

    if code != 0:
        err = (proc.stderr.read() if proc.stderr else "") or ""
        if err.strip():
            log_event(run_id, "error", err.strip()[:4000])
    return code, summary


# A verbose suite is thousands of lines and the run log renders whole in the UI.
# The interesting parts of a failure are the start and the end.
VERIFY_HEAD_LINES = 40
VERIFY_TAIL_LINES = 60


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill the whole process group. proc.kill() would only reach the shell."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        proc.kill()


def _log_output(run_id: int, out: str) -> None:
    """Log captured output as at most two events, head and tail."""
    lines = (out or "").strip().splitlines()
    if not lines:
        return
    if len(lines) <= VERIFY_HEAD_LINES + VERIFY_TAIL_LINES:
        log_event(run_id, "verify", "\n".join(lines))
        return
    omitted = len(lines) - VERIFY_HEAD_LINES - VERIFY_TAIL_LINES
    log_event(run_id, "verify", "\n".join(lines[:VERIFY_HEAD_LINES]))
    log_event(run_id, "verify",
              f"… {omitted} lines omitted …\n"
              + "\n".join(lines[-VERIFY_TAIL_LINES:]))


def run_verify(run_id: int, worktree: Path, command: str) -> tuple[str, int | None]:
    """Run the repo's own check inside the worktree. Returns (status, exit_code).

    ``shell=True`` so a repo declares what someone would actually type, and
    ``start_new_session`` so a timeout can kill the whole group — killing the
    shell alone would orphan the test run still holding the worktree.
    """
    # The command itself is not echoed: run_events is readable by any token the
    # owner minted, and access.repo_json deliberately keeps it owner-only.
    log_event(run_id, "verify", "running the repository's verify command")
    try:
        proc = subprocess.Popen(
            command, cwd=str(worktree), env=agent_env(), shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            errors="replace", start_new_session=True)
    except OSError as exc:
        # 'error', not 'failed': a check that could not start has not judged the
        # code. Reporting it as the repository's verdict is the same confusion
        # the 'error' status exists to prevent.
        log_event(run_id, "error", f"could not start the verify command: {exc}")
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
                      "the verify command left a process behind after the kill")
        _log_output(run_id, out)
        log_event(run_id, "error",
                  f"verify timed out after {config.VERIFY_TIMEOUT_SECONDS}s")
        return "timeout", 124

    code = proc.returncode
    _log_output(run_id, out)
    if code == 0:
        log_event(run_id, "verify", "verify passed")
        return "passed", 0
    log_event(run_id, "error", f"verify failed (exit {code})")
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


def commit_worktree(run_id: int, worktree: Path, branch: str, task: str,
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

    subject = task.strip().splitlines()[0][:72]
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

    ``review`` — done and checked, it wants your eyes.
    ``ready``  — the work never happened, so the card is available again.
    ``hold``   — work happened and was rejected. Leave it where it is: putting a
                 rejected card back in ready would just hand it to an agent to
                 redo, silently, with the same result.
    """
    if not card_id:
        return
    with cursor() as conn:
        card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        if card is None:
            return
        if outcome == "hold":
            conn.execute("UPDATE cards SET branch=?, updated_at=? WHERE id=?",
                         (branch, now(), card_id))
            return
        col = conn.execute(
            "SELECT * FROM board_columns WHERE board_id=? AND role=? ORDER BY position",
            (card["board_id"], outcome)).fetchone()
        if col is None:
            return
        tail = conn.execute("SELECT MAX(position) FROM cards WHERE column_id=?",
                            (col["id"],)).fetchone()[0] or 0.0
        conn.execute(
            "UPDATE cards SET column_id=?, position=?, branch=?, updated_at=? WHERE id=?",
            (col["id"], tail + 1024.0, branch, now(), card_id))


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
            print(f"[gitit] could not close run {run_id}: {summary}")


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

    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    base = repo["default_branch"]

    try:
        if worktree.exists():
            shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "add", "--force",
             "-B", branch, str(worktree), base],
            capture_output=True, text=True, check=True)
        log_event(run_id, "system", f"worktree ready on {branch} (from {base})")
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
    prompt_file: Path | None = None
    if policy.get("system_prompt"):
        # Beside the worktree, never inside it: the run must not be able to read
        # or rewrite its own instructions.
        prompt_file = config.WORK_DIR / f"run-{run_id}.system-prompt"
        prompt_file.write_text(policy["system_prompt"], encoding="utf-8")

    code: int | None = None      # the CLI's, so the handler can report it if known
    try:
        code, summary = run_cli(run_id, worktree, run["task"], policy, prompt_file)
        sha = commit_worktree(run_id, worktree, branch, run["task"],
                              policy.get("write_scope", "code"))

        if code != 0:
            # The work never happened, so there is nothing to verify and the card
            # is genuinely available again.
            _finish(run_id, "failed", summary or f"agent exited with code {code}",
                    code)
            land_card(run_id, run["card_id"], branch, "ready")
            return

        verify_cmd = (repo["verify_cmd"] or "").strip()
        if not sha:
            _finish(run_id, "succeeded",
                    summary or "Agent finished without changing any files.",
                    code, "skipped")
            land_card(run_id, run["card_id"], branch, "review")
            return
        if not verify_cmd:
            # No gate on this repo. Review still means "the agent stopped here",
            # and verify_status records that honestly rather than implying a pass.
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, "skipped")
            land_card(run_id, run["card_id"], branch, "review")
            return

        vstatus, vcode = run_verify(run_id, worktree, verify_cmd)
        if vstatus == "passed":
            _finish(run_id, "succeeded", summary or f"Pushed {branch}.",
                    code, vstatus, vcode)
            land_card(run_id, run["card_id"], branch, "review")
        else:
            note = ("verify timed out" if vstatus == "timeout"
                    else "the verify command could not run" if vstatus == "error"
                    else f"verify failed (exit {vcode})")
            _finish(run_id, "failed", f"{note} — {branch} is still there to look at.",
                    code, vstatus, vcode)
            land_card(run_id, run["card_id"], branch, "hold")
    except Exception as exc:              # noqa: BLE001 - a raise here would strand the run
        # 'error', not 'failed': the worker broke, which is not the repo's check
        # returning a verdict. Conflating them would put a red "check failed"
        # badge on a card whose tests were never run.
        log_event(run_id, "error", f"worker error: {exc}")
        _finish(run_id, "failed", f"worker error: {exc}", code, "error")
        land_card(run_id, run["card_id"], branch, "hold")
    finally:
        if prompt_file is not None:
            prompt_file.unlink(missing_ok=True)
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
    not hypothetical — `deploy/gitit.service` carries `Restart=on-failure`, so a
    crash-restart cycle strands whatever was in flight.

    Only safe at startup, and only because gitit runs one worker: if this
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
        print(f"[gitit] reconciled {len(rows)} run(s) orphaned by a restart")
    return len(rows)


class Worker:
    """A daemon thread polling for queued runs. One run at a time, on purpose."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        reconcile_orphans()
        self._thread = threading.Thread(target=self._loop, name="gitit-worker",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        print(f"[gitit] worker up — {config.AGENT_CLI}, "
              f"permission-mode {config.PERMISSION_MODE}")
        while not self._stop.is_set():
            try:
                run = claim_next()
                if run is None:
                    self._stop.wait(config.WORKER_POLL_SECONDS)
                    continue
                execute(run)
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gitit] worker error: {exc}")
                self._stop.wait(config.WORKER_POLL_SECONDS)
