"""Runs approved agent runs against a disposable git worktree.

The loop is deliberately small and boring:

    queued run -> claim it -> build a worktree off the bare repo
               -> drive the coding-agent CLI inside that worktree
               -> commit whatever it changed onto the run's branch
               -> move the card to review, tear the worktree down

Two rules shape everything here:

* **The worktree is the blast radius.** The agent's cwd is a throwaway checkout
  under ``data/work/``. It never sees the bare repo, the database, or any other
  project on the machine. Commits land on the run's own branch, never on a
  default branch, and nothing is ever force-pushed.
* **Subscription auth only, never an API key.** The CLI is invoked with
  ``ANTHROPIC_API_KEY`` and friends stripped from the environment, so it uses
  the logged-in subscription and a stray exported key cannot start billing.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import config, gitcmd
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


def _finish(run_id: int, status: str, summary: str, exit_code: int | None) -> None:
    with cursor() as conn:
        conn.execute(
            """UPDATE agent_runs SET status=?, summary=?, exit_code=?, finished_at=?
               WHERE id=?""",
            (status, summary[:4000], exit_code, now(), run_id))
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


def build_command(task: str, model: str) -> list[str]:
    cmd = [config.AGENT_CLI, "-p", task,
           "--output-format", "stream-json", "--verbose",
           "--permission-mode", config.PERMISSION_MODE]
    if model:
        cmd += ["--model", model]
    return cmd


def run_cli(run_id: int, worktree: Path, task: str, model: str) -> tuple[int, str]:
    """Drive the CLI, streaming its output into run_events. Returns (code, summary)."""
    cmd = build_command(task, model)
    log_event(run_id, "system", f"$ {config.AGENT_CLI} -p … "
                                f"--permission-mode {config.PERMISSION_MODE}"
                                + (f" --model {model}" if model else ""))
    proc = subprocess.Popen(
        cmd, cwd=str(worktree), env=agent_env(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)

    summary = ""
    deadline = time.time() + config.RUN_TIMEOUT_SECONDS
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
                log_event(run_id, "error",
                          f"timed out after {config.RUN_TIMEOUT_SECONDS}s")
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


def commit_worktree(run_id: int, worktree: Path, branch: str, task: str) -> str | None:
    """Commit whatever the agent changed. Returns the sha, or None if it was a no-op."""
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(worktree),
                           capture_output=True, text=True, check=False).stdout.strip()
    if not dirty:
        log_event(run_id, "system", "no file changes — nothing to commit")
        return None

    subject = task.strip().splitlines()[0][:72]
    subprocess.run(["git", "add", "-A"], cwd=str(worktree), check=True,
                   capture_output=True)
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
    changed = len([ln for ln in dirty.splitlines() if ln.strip()])
    log_event(run_id, "commit", f"committed {sha[:7]} on {branch} ({changed} files)")
    return sha


def land_card(run_id: int, card_id: int | None, branch: str, ok: bool) -> None:
    """Move the run's card to review (or back to ready if the run failed)."""
    if not card_id:
        return
    with cursor() as conn:
        card = conn.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        if card is None:
            return
        role = "review" if ok else "ready"
        col = conn.execute(
            "SELECT * FROM board_columns WHERE board_id=? AND role=? ORDER BY position",
            (card["board_id"], role)).fetchone()
        if col is None:
            return
        tail = conn.execute("SELECT MAX(position) FROM cards WHERE column_id=?",
                            (col["id"],)).fetchone()[0] or 0.0
        conn.execute(
            "UPDATE cards SET column_id=?, position=?, branch=?, updated_at=? WHERE id=?",
            (col["id"], tail + 1024.0, branch, now(), card_id))


def execute(run: sqlite3.Row) -> None:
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

    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET worktree=? WHERE id=?",
                     (str(worktree), run_id))

    try:
        code, summary = run_cli(run_id, worktree, run["task"], run["agent_model"] or "")
        sha = commit_worktree(run_id, worktree, branch, run["task"])
        ok = code == 0
        if ok and not sha:
            summary = summary or "Agent finished without changing any files."
        elif ok:
            summary = summary or f"Pushed {branch}."
        _finish(run_id, "succeeded" if ok else "failed",
                summary or f"agent exited with code {code}", code)
        land_card(run_id, run["card_id"], branch, ok)
    finally:
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "remove",
                        "--force", str(worktree)],
                       capture_output=True, check=False)
        shutil.rmtree(worktree, ignore_errors=True)
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                       capture_output=True, check=False)


# --------------------------------------------------------------------------- #
# loop
# --------------------------------------------------------------------------- #

class Worker:
    """A daemon thread polling for queued runs. One run at a time, on purpose."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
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
