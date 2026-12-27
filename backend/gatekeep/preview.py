"""Runs a ref's own start command so a person can look at the application.

A preview is the read-only sibling of a run. Same disposable-worktree shape,
opposite intent: a run exists to produce a commit, a preview exists to produce
a URL and is thrown away having changed nothing.

Three properties are load-bearing:

* **The checkout is detached and never committed to.** ``git worktree add
  --detach`` means there is no branch for the preview to move, so the ref you
  clicked is exactly the ref you are looking at, before and after.
* **The app binds loopback, and gatekeep is the only way in.** The previewed
  application has no authentication of its own. It is reached through
  ``/preview/{id}/`` on gatekeep's own origin, which resolves the actor and
  applies the repository's read rules first.
* **Nothing outlives being looked at.** Previews are reaped on idle, on a hard
  lifetime cap, when their process exits, and on restart. A forge that quietly
  accumulates listening servers is a worse problem than one that makes you
  press the button again.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

from . import config, gitcmd
from .gitcmd import GitError, list_tree, run
from .db import cursor, now
from .worker import BANNED_ENV

LIVE = ("starting", "running")

# Set by the proxy, not by us. Kept short so a stuck upstream cannot pile up
# request threads faster than it answers them.
PROXY_TIMEOUT_SECONDS = 60

# Standard hop-by-hop set, plus the two the transport layer owns on each side.
# `transfer-encoding` matters most: http.client de-chunks for us, so forwarding
# the header would describe a body that is no longer chunked.
HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length", "host",
})

# Dropped from the response so the app can be shown in the preview pane. The
# proxy is same-site and owner-only either way, so this protects nobody it used
# to protect — it only stops a framework's default from blanking the panel. An
# app that also sends `frame-ancestors` in its CSP still will, which is why the
# UI keeps "Open in a new tab" beside the pane.
STRIP_FROM_RESPONSE = frozenset({"x-frame-options"})

# One preview starts at a time. Port allocation reads the table and then writes
# to it, and two clicks land in two request threads.
_start_lock = threading.Lock()


# --------------------------------------------------------------------------- #
# paths and processes
# --------------------------------------------------------------------------- #

def _under_preview_dir(path: Path) -> bool:
    """Whether a path is one we built. Guards every removal, for the same
    reason gitcmd.delete_repo guards its own (rule 10)."""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return config.PREVIEW_DIR.resolve() in resolved.parents


def proc_start_time(pid: int) -> int | None:
    """The kernel's start time for `pid`, in clock ticks since boot. With the
    pid it names one process for good: a recycled pid gets a new one."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    # comm sits in parentheses and may contain spaces, so count from the last
    # ')' — the field after it is state (3), and starttime is field 22.
    try:
        return int(data[data.rindex(b")") + 2:].split()[19])
    except (ValueError, IndexError):
        return None


def we_started(row: sqlite3.Row) -> bool:
    """Whether the row's pid is still the process we spawned.

    PIDs are recycled, and a preview row can outlive its process by a restart.
    Killing on a stored number alone would eventually kill something else, so
    the pid is paired with the start time recorded when it was spawned.

    This used to compare /proc/<pid>/cwd to the worktree instead, which was
    wrong twice over: a start command that begins `cd sub && ...` moves the
    shell's cwd and got its healthy server reaped five seconds later, and a
    sandboxed process reads its cwd in its own mount namespace.
    """
    pid = row["pid"]
    if not pid:
        return False
    stamp = row["start_time"]
    if stamp is not None:
        return proc_start_time(pid) == stamp
    # A row from before start_time was recorded. The old heuristic, for the
    # one restart it takes for such rows to be gone.
    try:
        return (bool(row["worktree"]) and
                os.readlink(f"/proc/{pid}/cwd") == str(Path(row["worktree"]).resolve()))
    except OSError:
        return False



def terminate_group(pid: int) -> int | None:
    """SIGTERM the process group, then SIGKILL what is left.

    The group, not the process: the command runs under a shell, so signalling
    the pid alone reaches the shell and orphans the server it started.
    """
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        return None
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        _, status = os.waitpid(pid, os.WNOHANG)
        return os.waitstatus_to_exitcode(status)
    except (ChildProcessError, OSError):
        return None


# --------------------------------------------------------------------------- #
# ports
# --------------------------------------------------------------------------- #

def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((config.PREVIEW_HOST, port))
        except OSError:
            return False
    return True


def _allocate_port(conn: sqlite3.Connection) -> int:
    taken = {r["port"] for r in conn.execute(
        f"SELECT port FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
        LIVE)}
    for port in range(config.PREVIEW_PORT_MIN, config.PREVIEW_PORT_MAX + 1):
        if port not in taken and port_free(port):
            return port
    raise RuntimeError(
        f"no free port in {config.PREVIEW_PORT_MIN}-{config.PREVIEW_PORT_MAX}")


def next_free_port() -> int | None:
    """The port a preview started right now would get. Informational only —
    nothing is reserved, and by the time anyone acts on it the answer may have
    changed, which is exactly why the real allocation happens at start."""
    with cursor() as conn:
        try:
            return _allocate_port(conn)
        except RuntimeError:
            return None


def free_port_count() -> int:
    with cursor() as conn:
        taken = {r["port"] for r in conn.execute(
            f"SELECT port FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
            LIVE)}
    return sum(1 for p in range(config.PREVIEW_PORT_MIN, config.PREVIEW_PORT_MAX + 1)
               if p not in taken and port_free(p))


def accepting(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((config.PREVIEW_HOST, port)) == 0


# --------------------------------------------------------------------------- #
# environment
# --------------------------------------------------------------------------- #

SANDBOX_HOME = "/home/preview"
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"
_SANDBOX_KEEP = ("LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ")


def preview_env(port: int, sandboxed: bool = False) -> dict[str, str]:
    """What the start command sees.

    ``ANTHROPIC_*`` is stripped for the same reason the worker strips it: a
    preview command is arbitrary and may well shell out to a coding agent, and
    subscription auth is the only auth gatekeep ever uses (rule 5).

    A sandboxed command gets an allowlist instead of a denylist: gatekeep's own
    environment is whatever systemd and a login shell put there, and none of
    it is another account's business.

    PORT and HOST are the two variables essentially every dev server already
    reads. A repo whose framework wants a different name spells that out in its
    own start command — ``vite --port $PORT`` — rather than us guessing.
    """
    if sandboxed:
        env = {k: os.environ[k] for k in _SANDBOX_KEEP if k in os.environ}
        env["PATH"] = SANDBOX_PATH
        env["HOME"] = SANDBOX_HOME
    else:
        env = {k: v for k, v in os.environ.items() if k not in BANNED_ENV}
    env["PORT"] = str(port)

    env["HOST"] = config.PREVIEW_HOST
    env["GATEKEEP_PREVIEW_PORT"] = str(port)
    env["GATEKEEP_PREVIEW_HOST"] = config.PREVIEW_HOST
    return env


# --------------------------------------------------------------------------- #
# the sandbox
# --------------------------------------------------------------------------- #
# A preview of someone else's repository is their shell command running on
# this machine as gatekeep's own user. bwrap gives it a filesystem with the
# system's toolchains and exactly one writable directory — the worktree — and
# nothing else: not the repo store, not this account's home, not another
# preview. It shares the host's network namespace on purpose, because the proxy
# reaches the app over loopback; docs/reference.md says what that leaves open.

_sandbox_cache: dict[str, bool] = {}


def sandbox_available() -> bool:
    """Whether bwrap is here and can build a namespace. Probed once per binary
    path — a kernel that refuses unprivileged user namespaces fails here, not
    on a stranger's first press."""
    binary = shutil.which(config.BWRAP_BIN)
    if not binary:
        return False
    if binary not in _sandbox_cache:
        try:
            # The same binds a real preview gets, so a host where /bin or the
            # loader lives somewhere unexpected fails here rather than later.
            probe = subprocess.run(
                sandbox_argv(Path("/tmp")) + ["/bin/sh", "-c", "true"],
                capture_output=True, timeout=15)
            _sandbox_cache[binary] = probe.returncode == 0

        except (OSError, subprocess.SubprocessError):
            _sandbox_cache[binary] = False
    return _sandbox_cache[binary]


def bwrap_base() -> list[str]:
    """The part of every sandbox that is the same: the system's toolchains
    read-only, a fresh /proc, /dev and /tmp, and nothing from `/` itself — so
    anything not named here (/home, the data directory, /root, /mnt) does not
    exist inside. A run's sandbox (`worker.sandbox_argv`) builds on this."""
    argv = [shutil.which(config.BWRAP_BIN) or config.BWRAP_BIN]
    for d in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/etc", "/opt"):
        argv += ["--ro-bind-try", d, d]
    for src, dst in config.PREVIEW_SANDBOX_RO_BINDS:
        argv += ["--ro-bind-try", src, dst]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    return argv


# The whole tree — outer bwrap, its init, the shell, the app — shares our
# process group, so a killpg reaches all of it. Two flags that look like
# hardening are deliberately absent: --new-session would move the child out of
# that group, and --die-with-parent binds to the *thread* that spawned it,
# which under run_in_threadpool is gone within the second — the outer bwrap got
# SIGKILLed while the server inside it lived on, the opposite of its promise.
BWRAP_NAMESPACES = ["--unshare-pid", "--unshare-ipc", "--unshare-uts",
                    "--unshare-cgroup-try"]


def sandbox_argv(worktree: Path) -> list[str]:
    """The bwrap invocation a sandboxed preview runs under: the base, an empty
    home, and the worktree as the one writable place — bound at its own
    absolute path, not at some /app, so /proc/<pid>/cwd, stack traces and log
    paths read the same whether or not a preview was sandboxed."""
    return bwrap_base() + [
        "--tmpfs", SANDBOX_HOME, "--setenv", "HOME", SANDBOX_HOME,
        "--bind", str(worktree), str(worktree), "--chdir", str(worktree),
        *BWRAP_NAMESPACES, "--",
    ]


# --------------------------------------------------------------------------- #
# rows
# --------------------------------------------------------------------------- #

def to_json(row: sqlite3.Row) -> dict[str, Any]:

    """Serialize a preview. The command is never in here — it is owner-only on
    the repo, and a preview is readable by anyone who can read the repo."""
    return {
        "id": row["id"],
        "repo_id": row["repo_id"],
        "ref": row["ref"],
        "sha": row["sha"],
        "port": row["port"],
        "status": row["status"],
        "kind": row["kind"],
        "detail": row["detail"],
        "url": f"/preview/{row['id']}/",
        "started_by": row["started_by_name"],
        "created_at": row["created_at"],
        "ready_at": row["ready_at"],
        "last_seen": row["last_seen"],
        "stopped_at": row["stopped_at"],
        "exit_code": row["exit_code"],
        "sandboxed": bool(row["sandboxed"]),
        "started_by_id": row["started_by"],
    }



def get(conn: sqlite3.Connection, preview_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM previews WHERE id=?", (preview_id,)).fetchone()


def live_for_repo(conn: sqlite3.Connection, repo_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"""SELECT * FROM previews WHERE repo_id=?
            AND status IN ({','.join('?' * len(LIVE))}) ORDER BY id DESC""",
        (repo_id, *LIVE)).fetchall()


def recent_for_repo(conn: sqlite3.Connection, repo_id: int,
                    limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM previews WHERE repo_id=? ORDER BY id DESC LIMIT ?",
        (repo_id, limit)).fetchall()


def touch(preview_id: int) -> None:
    """Called by the proxy on every forwarded request. This is the whole idle
    clock: API polling deliberately does not bump it, or having the page open
    would keep a preview alive forever without anyone looking at the app."""
    with cursor() as conn:
        conn.execute("UPDATE previews SET last_seen=? WHERE id=?", (now(), preview_id))


def tail_log(row: sqlite3.Row, max_bytes: int = 16000) -> str:
    path = Path(row["log_path"] or "")
    if not path.is_file():
        return ""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read()
    except OSError as exc:
        return f"(could not read the log: {exc})"
    text = data.decode("utf-8", "replace")
    return text if size <= max_bytes else text.split("\n", 1)[-1]


# --------------------------------------------------------------------------- #
# starting
# --------------------------------------------------------------------------- #

def start(repo: sqlite3.Row, ref: str, user_id: int, user_name: str,
          sandboxed: bool = False) -> sqlite3.Row:
    """Check out `ref`, run the repo's start command against it, return the row.

    Returns as soon as the process is spawned; readiness is decided by a probe
    thread, so the UI can show "starting" rather than blocking on a server that
    takes forty seconds to compile. Raises RuntimeError with a message meant to
    be shown to the person who pressed the button.

    `sandboxed` is decided by the caller from who is asking; it is never
    downgraded here. If the sandbox cannot be built the answer is no preview,
    not an unsandboxed one.
    """
    command = (repo["preview_cmd"] or "").strip()
    if not command:
        raise RuntimeError("this repository has no start command yet")
    if sandboxed and not sandbox_available():
        raise RuntimeError("this instance cannot sandbox a preview — bwrap is missing")


    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    if gitcmd.is_empty(git_dir):
        raise RuntimeError("there is nothing to preview — the repository is empty")
    try:
        sha = gitcmd.resolve(git_dir, ref)
    except gitcmd.GitError as exc:
        raise RuntimeError(f"no such ref: {ref}") from exc

    with _start_lock:
        with cursor() as conn:
            _reconcile(conn)
            live_sql = ','.join('?' * len(LIVE))
            # Per starter, not per repo: a preview is one person's process.
            # Matching on repo and ref alone would hand a visitor the owner's
            # running, unsandboxed server as "already up".
            existing = conn.execute(
                f"""SELECT * FROM previews WHERE repo_id=? AND ref=? AND started_by=?
                    AND status IN ({live_sql})""",
                (repo["id"], ref, user_id, *LIVE)).fetchone()
            # Same ref, already up: hand back the one that is running rather
            # than racing a second server onto a second port for one branch.
            if existing is not None and existing["sha"] == sha:
                return existing
            mine = conn.execute(
                f"SELECT COUNT(*) FROM previews WHERE started_by=? AND status IN ({live_sql})",
                (user_id, *LIVE)).fetchone()[0]
            total = conn.execute(
                f"SELECT COUNT(*) FROM previews WHERE status IN ({live_sql})",
                LIVE).fetchone()[0]
            if existing is None and mine >= config.PREVIEW_MAX:
                raise RuntimeError(
                    f"you have {mine} previews running "
                    f"(the cap is {config.PREVIEW_MAX}) — stop one first")
            if existing is None and total >= config.PREVIEW_MAX_TOTAL:
                raise RuntimeError(
                    f"{total} previews are running on this instance "
                    f"(the ceiling is {config.PREVIEW_MAX_TOTAL}) — try again later")
            port = _allocate_port(conn)
            ts = now()
            cur = conn.execute(
                """INSERT INTO previews (repo_id, ref, sha, port, status, worktree,
                                         log_path, started_by, started_by_name,
                                         sandboxed, created_at, last_seen)
                   VALUES (?,?,?,?,'starting','','',?,?,?,?,?)""",
                (repo["id"], ref, sha, port, user_id, user_name, int(sandboxed), ts, ts))

            preview_id = cur.lastrowid

        # The stale preview of an older commit on this ref is replaced, not
        # stacked on: clicking Start on a branch you just pushed to should give
        # you the branch, not the last time you looked at it.
        if existing is not None:
            stop(existing["id"], f"superseded by preview #{preview_id}")

        worktree = config.PREVIEW_DIR / f"preview-{preview_id}"
        log_path = config.PREVIEW_DIR / f"preview-{preview_id}.log"
        try:
            checkout_detached(git_dir, worktree, sha)
        except RuntimeError as exc:
            _mark_failed(preview_id, str(exc))
            raise

        with cursor() as conn:
            conn.execute("UPDATE previews SET worktree=?, log_path=? WHERE id=?",
                         (str(worktree), str(log_path), preview_id))

        try:
            log = log_path.open("wb", buffering=0)
        except OSError as exc:
            _teardown(git_dir, worktree)
            _mark_failed(preview_id, f"could not open a log file: {exc}")
            raise RuntimeError(f"could not open a log file: {exc}") from exc

        log.write(f"$ {command}{'   (sandboxed)' if sandboxed else ''}\n".encode())
        try:
            # A shell either way, so a repo declares what someone would actually
            # type; sandboxed, that shell is inside bwrap and gatekeep's own argv is
            # a list. start_new_session so the whole tree can be signalled later
            # — killing the shell alone leaves the server holding the port.
            env = preview_env(port, sandboxed=sandboxed)
            if user_id == repo["owner_id"]:
                # The owner trying their own app gets its secrets; nobody
                # else's preview ever does (rule 30).
                from . import apps
                with cursor() as conn:
                    env.update(apps.secret_env(conn, repo["id"]))
            if sandboxed:
                proc = subprocess.Popen(
                    sandbox_argv(worktree) + ["/bin/sh", "-c", command],
                    cwd=str(worktree), env=env,
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True)
            else:
                proc = subprocess.Popen(
                    command, cwd=str(worktree), env=env, shell=True,
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True)

        except OSError as exc:
            log.close()
            _teardown(git_dir, worktree)
            _mark_failed(preview_id, f"could not start the command: {exc}")
            raise RuntimeError(f"could not start the command: {exc}") from exc
        finally:
            # The child holds its own descriptor; ours would only keep the file
            # open for as long as the request thread lives.
            log.close()

        with cursor() as conn:
            conn.execute("UPDATE previews SET pid=?, start_time=? WHERE id=?",
                         (proc.pid, proc_start_time(proc.pid), preview_id))
            row = get(conn, preview_id)


    threading.Thread(target=_probe, args=(preview_id, port, proc),
                     name=f"gatekeep-preview-{preview_id}", daemon=True).start()
    return row


def checkout_detached(git_dir: Path, worktree: Path, sha: str) -> None:
    """A detached worktree at `sha`. Detached on purpose: a preview must not be
    able to move the ref it is previewing (rule 6's reasoning, one step over)."""
    if worktree.exists() and _under_preview_dir(worktree):
        shutil.rmtree(worktree, ignore_errors=True)
    try:
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "add", "--detach",
             "--force", str(worktree), sha],
            capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"could not check the ref out: {exc.stderr.strip()[:300]}") from exc
    except OSError as exc:
        raise RuntimeError(f"could not check the ref out: {exc}") from exc


def _probe(preview_id: int, port: int, proc: subprocess.Popen) -> None:
    """Watch the command until it tells us what it is.

    Not everything worth looking at is a web server. A build, a migration, a
    test run, a one-shot script — those are perfectly good things to run against
    a ref, and the first version of this called every one of them a failure
    because it never opened a port. So the classification is observational:

    * opens the port  -> ``web``, and the pane shows the app
    * exits first     -> ``cli``, and its exit code is the verdict; the pane
                         shows what it printed
    * neither, but is still alive and talking -> ``cli`` and still running, a
                         live log. A watcher is not a failure either.

    Only a command that goes the whole window silent and portless is 'failed',
    which is now a narrow claim rather than the default one.
    """
    deadline = time.monotonic() + config.PREVIEW_BOOT_SECONDS
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            _mark_exited(preview_id, code)
            return
        if accepting(port):
            with cursor() as conn:
                # Only from 'starting': a stop that landed while we were probing
                # has already had the last word, and must not be undone here.
                conn.execute(
                    """UPDATE previews SET status='running', kind='web', ready_at=?,
                              last_seen=?, detail='' WHERE id=? AND status='starting'""",
                    (now(), now(), preview_id))
            return
        time.sleep(0.25)

    # Still going, never bound. If it has printed anything it is doing something
    # — a watcher, a long build — and the honest report is "running, no web
    # server", with its output as the thing you look at.
    if _has_output(preview_id):
        with cursor() as conn:
            conn.execute(
                """UPDATE previews SET status='running', kind='cli', ready_at=?,
                          last_seen=?, detail='no web server — showing its output'
                   WHERE id=? AND status='starting'""",
                (now(), now(), preview_id))
        return

    _mark_failed(
        preview_id,
        f"nothing on port {port} and nothing printed after "
        f"{config.PREVIEW_BOOT_SECONDS}s — if this is a web server, check it "
        f"binds $PORT on {config.PREVIEW_HOST}")
    stop(preview_id, "")


def _has_output(preview_id: int) -> bool:
    """Whether the command itself has printed anything.

    start() echoes the command into the log as its first line, so "has output"
    means a second one — counting bytes would make every command look busy.
    """
    with cursor() as conn:
        row = get(conn, preview_id)
    if row is None or not row["log_path"]:
        return False
    try:
        with open(row["log_path"], "rb") as fh:
            return len(fh.read(65536).splitlines()) > 1
    except OSError:
        return False


def _sandbox_complaint(preview_id: int) -> str:
    with cursor() as conn:
        row = get(conn, preview_id)
    if row is None or not row["sandboxed"] or not row["log_path"]:
        return ""
    try:
        with open(row["log_path"], "rb") as fh:
            lines = fh.read(65536).splitlines()
    except OSError:
        return ""
    second = lines[1].decode("utf-8", "replace") if len(lines) > 1 else ""
    return second[:300] if second.startswith("bwrap:") else ""


def _mark_failed(preview_id: int, detail: str) -> None:

    with cursor() as conn:
        conn.execute(
            """UPDATE previews SET status='failed', detail=?, stopped_at=?
               WHERE id=? AND status IN ('starting','running')""",
            (detail[:1000], now(), preview_id))


def _mark_exited(preview_id: int, code: int | None) -> None:
    """The command finished on its own.

    For anything that never opened a port that is not a malfunction, it is the
    whole point — so the wording turns on the exit code, not on the fact that it
    stopped. "exited on its own (code 0)" beside a hidden log is what made a
    clean CLI run look like a crash.
    """
    if code == 0:
        detail = "finished — exit 0"
    elif code is None:
        detail = "the command is no longer running"
    else:
        detail = f"the command failed — exit {code}"
        # bwrap's own failures exit 1 with a `bwrap:` line, which would
        # otherwise be reported as the repo's command failing — a confusing
        # lie about somebody else's code.
        complaint = _sandbox_complaint(preview_id)
        if complaint:
            detail = f"the sandbox could not start — {complaint}"
    with cursor() as conn:

        # kind only moves off 'pending': a web server that came up and later
        # exited is still a web preview, and its pane should say so.
        conn.execute(
            """UPDATE previews
                  SET status='exited', exit_code=?, stopped_at=?, detail=?,
                      kind=CASE WHEN kind='pending' THEN 'cli' ELSE kind END
                WHERE id=? AND status IN ('starting','running')""",
            (code, now(), detail, preview_id))


# --------------------------------------------------------------------------- #
# stopping
# --------------------------------------------------------------------------- #

def stop(preview_id: int, detail: str = "") -> sqlite3.Row | None:
    """Kill the process, remove the worktree, close the row. Idempotent."""
    with cursor() as conn:
        row = get(conn, preview_id)
        if row is None:
            return None
        if row["status"] in LIVE:
            conn.execute(
                """UPDATE previews SET status='stopped', stopped_at=?, detail=?
                   WHERE id=?""", (now(), detail[:1000], preview_id))

    if we_started(row):
        code = terminate_group(row["pid"])
        if code is not None:
            with cursor() as conn:
                conn.execute("UPDATE previews SET exit_code=? WHERE id=?",
                             (code, preview_id))

    if row["worktree"]:
        repo = _repo_for(row["repo_id"])
        git_dir = (gitcmd.repo_path(repo["owner_name"], repo["name"])
                   if repo is not None else None)
        _teardown(git_dir, Path(row["worktree"]))

    with cursor() as conn:
        return get(conn, preview_id)


def _repo_for(repo_id: int) -> sqlite3.Row | None:
    with cursor() as conn:
        return conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo_id,)).fetchone()


def _teardown(git_dir: Path | None, worktree: Path) -> None:
    if git_dir is not None and git_dir.exists():
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "remove", "--force",
             str(worktree)], capture_output=True, check=False)
    if _under_preview_dir(worktree):
        shutil.rmtree(worktree, ignore_errors=True)
    if git_dir is not None and git_dir.exists():
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                       capture_output=True, check=False)


# --------------------------------------------------------------------------- #
# reaping
# --------------------------------------------------------------------------- #

def _age(iso: str | None) -> float:
    """Seconds since an ISO timestamp, or 0 for one we cannot read.

    timegm, not mktime: db.now() writes UTC, and mktime would read it as local
    time — which is right for exactly one machine and silently off by hours on
    every other one.
    """
    if not iso:
        return 0.0
    try:
        stamp = calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return 0.0
    return max(0.0, time.time() - stamp)


def _probe_owns(row: sqlite3.Row) -> bool:
    """Whether the probe thread is still the authority on this row.

    A 'starting' row belongs to its probe until the boot window closes. The
    reaper decides liveness from /proc, which says "gone" both for a command
    that crashed and for one that finished a millisecond ago — so a reaper
    sweep landing inside that window steals the verdict and records exit_code
    NULL, losing the exit code the probe was about to read. A fast CLI (`--help`
    and friends) loses that race almost every time.
    """
    return (row["status"] == "starting"
            and _age(row["created_at"]) < config.PREVIEW_BOOT_SECONDS + 5)


def _reconcile(conn: sqlite3.Connection) -> None:
    """Close rows whose process is gone. Cheap, so it runs before every read
    that matters — a preview whose server crashed should not still read as
    running just because nobody has polled since."""
    rows = conn.execute(
        f"SELECT * FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
        LIVE).fetchall()
    for row in rows:
        if _probe_owns(row):
            continue
        if not we_started(row):
            conn.execute(
                """UPDATE previews SET status='exited', stopped_at=?,
                          detail='the command is no longer running',
                          kind=CASE WHEN kind='pending' THEN 'cli' ELSE kind END
                   WHERE id=?""", (now(), row["id"]))


def sweep() -> None:
    """One pass of the reaper: dead processes, idle previews, expired ones."""
    with cursor() as conn:
        rows = conn.execute(
            f"SELECT * FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
            LIVE).fetchall()
    for row in rows:
        if _probe_owns(row):
            continue
        if not we_started(row):
            _mark_exited(row["id"], None)
            if row["worktree"]:
                _teardown(_git_dir_for(row["repo_id"]), Path(row["worktree"]))
            continue
        if _age(row["created_at"]) > config.PREVIEW_MAX_SECONDS:
            stop(row["id"], f"stopped after {config.PREVIEW_MAX_SECONDS // 3600}h")
        elif (row["status"] == "running"
              and _age(row["last_seen"]) > config.PREVIEW_IDLE_SECONDS):
            stop(row["id"],
                 f"stopped after {config.PREVIEW_IDLE_SECONDS // 60} minutes idle")


def _git_dir_for(repo_id: int) -> Path | None:
    repo = _repo_for(repo_id)
    if repo is None:
        return None
    try:
        return gitcmd.repo_path(repo["owner_name"], repo["name"])
    except gitcmd.GitError:
        return None


def reap_orphans() -> int:
    """Stop everything at startup.

    ``start_new_session`` means a preview survives gatekeep exiting, so a restart
    would otherwise leave servers holding ports with no row able to reach them.
    Only safe here, and only because gatekeep runs one process: nothing can have
    started a preview yet.
    """
    with cursor() as conn:
        rows = conn.execute(
            f"SELECT id FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
            LIVE).fetchall()
    for row in rows:
        stop(row["id"], "gatekeep restarted")
    # Worktrees whose row is already gone — a deleted repo cascades the rows
    # away without ever reaching the disk.
    for path in config.PREVIEW_DIR.glob("preview-*"):
        if path.is_dir() and not any(path.iterdir()):
            shutil.rmtree(path, ignore_errors=True)
    if rows:
        print(f"[gatekeep] stopped {len(rows)} preview(s) left by a restart")
    return len(rows)


class Reaper:
    """A daemon thread that stops previews nobody is looking at any more.

    Runs whether or not the worker does: a preview is something a person
    started, so it must be cleaned up even on a forge that never executes runs.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        reap_orphans()
        self._thread = threading.Thread(target=self._loop, name="gatekeep-preview-reaper",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with cursor() as conn:
            ids = [r["id"] for r in conn.execute(
                f"SELECT id FROM previews WHERE status IN ({','.join('?' * len(LIVE))})",
                LIVE).fetchall()]
        for preview_id in ids:
            stop(preview_id, "gatekeep shut down")

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                sweep()
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] preview reaper error: {exc}")
            self._stop.wait(config.PREVIEW_REAP_SECONDS)


# --------------------------------------------------------------------------- #
# suggesting a start command
# --------------------------------------------------------------------------- #
#
# gatekeep reads the ref and proposes a command, because writing one by hand is
# where this feature actually goes wrong: people forget to bind $PORT.
#
# The rule that shapes all of it: **a suggestion is built from gatekeep's own
# templates, never assembled out of repository text.** A branch's files are
# data (global rule 3), and the thing being composed here is a shell command a
# human is one click from saving as host execution. So detection reads *facts*
# — does package.json exist, what are its script names, does the entry file
# mention --port — and the only repo-derived values that ever reach a command
# are single tokens matched against _SAFE_*, which cannot contain a space, a
# quote, or a shell metacharacter. Nothing is ever copied verbatim: notably not
# the README's own "how to run" block, which is the most tempting signal here
# and the one that would hand a branch author a command line.

# Deliberately stricter than either ecosystem allows. A name that does not fit
# is dropped, not escaped — a suggestion is a convenience, and there is no
# convenience worth a quoting bug on this path.
_SAFE_SCRIPT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_SAFE_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# Enough to read a manifest, not enough to be a denial of service.
_PEEK_BYTES = 64 * 1024
_MAX_ROOT_DIRS = 24


def _peek(git_dir: Path, ref: str, path: str) -> str:
    """Read a small text file out of the bare repo. '' when it is missing,
    binary, or too big to be the manifest we were hoping for."""
    try:
        raw = run(git_dir, "cat-file", "blob", f"{ref}:{path}", text=False)
    except GitError:
        return ""
    if len(raw) > _PEEK_BYTES or b"\0" in raw[:4000]:
        return ""
    return raw.decode("utf-8", "replace")


def _node_candidates(git_dir: Path, ref: str) -> list[dict[str, str]]:
    body = _peek(git_dir, ref, "package.json")
    if not body:
        return []
    try:
        pkg = json.loads(body)
    except ValueError:
        return []
    scripts = pkg.get("scripts")
    if not isinstance(scripts, dict):
        return []

    # The script's *text* classifies it and is then thrown away; only its name
    # can reach the command, and only after _SAFE_SCRIPT.
    def flavour(name: str) -> str:
        text = scripts.get(name)
        text = text.lower() if isinstance(text, str) else ""
        for tool in ("vite", "next", "react-scripts", "astro", "nuxt"):
            if tool in text:
                return tool
        return ""

    out = []
    for name in ("dev", "start", "serve", "preview"):
        if name not in scripts or not _SAFE_SCRIPT.match(name):
            continue
        tool = flavour(name)
        if tool in ("vite", "astro", "nuxt"):
            cmd = f"npm run {name} -- --host $HOST --port $PORT"
            why = f"package.json runs {tool} in “{name}”"
        elif tool == "next":
            cmd = f"npm run {name} -- -H $HOST -p $PORT"
            why = f"package.json runs Next.js in “{name}”"
        elif tool == "react-scripts":
            cmd = f"HOST=$HOST PORT=$PORT npm run {name}"
            why = f"package.json runs react-scripts in “{name}”; it reads $PORT"
        else:
            cmd = f"npm run {name}"
            why = (f"package.json has a “{name}” script — check it binds $PORT, "
                   f"gatekeep could not tell from the script itself")
        out.append({"command": cmd, "why": why})
    return out


def _python_candidates(git_dir: Path, ref: str,
                       names: dict[str, str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    if "manage.py" in names:
        out.append({"command": "python3 manage.py runserver $HOST:$PORT",
                    "why": "manage.py at the root — Django's own dev server"})

    # A package with __main__.py is runnable as `python -m <pkg>`, which is the
    # shape sample-app uses and a very common one for stdlib-only apps.
    dirs = [n for n, t in names.items() if t == "dir"][:_MAX_ROOT_DIRS]
    for name in dirs:
        if not _SAFE_MODULE.match(name):
            continue
        entry = _peek(git_dir, ref, f"{name}/__main__.py")
        if not entry:
            continue
        # Whether the flags exist is a fact about the file; the flag spellings
        # below are gatekeep's, not the file's.
        flags = ""
        if "--host" in entry:
            flags += " --host $HOST"
        if "--port" in entry:
            flags += " --port $PORT"
        why = (f"{name}/__main__.py is runnable with python -m"
               + (f", and takes{flags.replace(' $HOST', '').replace(' $PORT', '')}"
                  if flags else " — check how it takes a port"))
        out.append({"command": f"python3 -m {name}{flags}", "why": why})
    return out


def _asgi_candidates(git_dir: Path, ref: str,
                     names: dict[str, str]) -> list[dict[str, str]]:
    for module in ("main", "app", "server"):
        body = _peek(git_dir, ref, f"{module}.py")
        if not body:
            continue
        if "FastAPI(" in body or "APIRouter(" in body:
            return [{"command": f"uvicorn {module}:app --host $HOST --port $PORT",
                     "why": f"{module}.py builds a FastAPI app"}]
        if "Flask(" in body:
            return [{"command": f"flask --app {module} run --host $HOST --port $PORT",
                     "why": f"{module}.py builds a Flask app"}]
    return []


def suggest_commands(git_dir: Path, ref: str) -> list[dict[str, str]]:
    """Ranked start commands for this ref, best guess first.

    Every one is gatekeep's own template. Nothing here executes anything, reads
    outside the bare repo, or copies a string out of the repository.
    """
    try:
        entries = list_tree(git_dir, ref, "")
    except GitError:
        return []
    names = {e["name"]: e["type"] for e in entries}

    out = _node_candidates(git_dir, ref)
    out += _python_candidates(git_dir, ref, names)
    out += _asgi_candidates(git_dir, ref, names)

    if "index.html" in names and not out:
        out.append({"command": "python3 -m http.server $PORT --bind $HOST",
                    "why": "index.html at the root and no build step in sight"})

    seen, unique = set(), []
    for c in out:
        if c["command"] not in seen:
            seen.add(c["command"])
            unique.append(c)
    return unique[:5]


# --------------------------------------------------------------------------- #
# proxying
# --------------------------------------------------------------------------- #

_LOCATION_ABS = re.compile(r"^https?://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)"
                           r"(?::\d+)?(?=/|$)", re.I)


def rewrite_location(value: str, preview_id: int) -> str:
    """Keep a redirect inside the proxy.

    An app that answers ``302 Location: /login`` means its own ``/login``, which
    on gatekeep's origin is a page that does not exist. Root-relative and
    loopback-absolute targets are pulled back under the preview prefix;
    anything genuinely elsewhere is left alone.
    """
    stripped = _LOCATION_ABS.sub("", value, count=1)
    if stripped.startswith("/") and not stripped.startswith(f"/preview/{preview_id}/"):
        return f"/preview/{preview_id}{stripped}"
    return value


def _scrub_cookie(header: str) -> str:
    """Drop gatekeep's own session cookie on the way through.

    The previewed app is code off a branch, and it is about to be handed the
    browser's cookies for gatekeep's origin. It already runs as this user, so this
    is not a privilege boundary — but a preview has no business reading the
    session that authorised it, and the app's own cookies still get through.
    """
    from .auth import SESSION_COOKIE
    kept = [c for c in header.split(";")
            if c.strip().split("=", 1)[0] != SESSION_COOKIE]
    return ";".join(kept).strip()


class ProxyError(RuntimeError):
    pass


def forward(row: sqlite3.Row, method: str, path: str, query: str,
            headers: list[tuple[str, str]], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
    """One request to the previewed app. Blocking; callers run it off the loop.

    Whole responses are buffered rather than streamed. A dev preview serves
    pages and assets, and buffering is what lets the response headers be
    rewritten before anything reaches the browser.
    """
    target = path if path.startswith("/") else f"/{path}"
    if query:
        target = f"{target}?{query}"

    out = [(k, _scrub_cookie(v) if k.lower() == "cookie" else v)
           for k, v in headers if k.lower() not in HOP_BY_HOP]
    out = [(k, v) for k, v in out if v != ""]
    out.append(("host", f"{config.PREVIEW_HOST}:{row['port']}"))
    # Tells an app behind the proxy where its links actually live. Frameworks
    # that honour these produce working URLs without knowing about gatekeep.
    out.append(("x-forwarded-prefix", f"/preview/{row['id']}"))
    out.append(("x-forwarded-proto", "http"))

    conn = HTTPConnection(config.PREVIEW_HOST, row["port"],
                          timeout=PROXY_TIMEOUT_SECONDS)
    try:
        conn.request(method, target, body=body or None, headers=dict(out))
        resp = conn.getresponse()
        payload = resp.read(config.PREVIEW_MAX_BODY_BYTES + 1)
        if len(payload) > config.PREVIEW_MAX_BODY_BYTES:
            raise ProxyError("the preview sent a response larger than the proxy limit")
        kept = [(k, v) for k, v in resp.getheaders()
                if k.lower() not in HOP_BY_HOP
                and k.lower() not in STRIP_FROM_RESPONSE]
        kept = [(k, rewrite_location(v, row["id"]) if k.lower() == "location" else v)
                for k, v in kept]
        return resp.status, kept, payload
    except (OSError, HTTPException) as exc:
        raise ProxyError(f"the preview did not answer: {exc}") from exc
    finally:
        conn.close()

# Shared with deploy.py under their public names; the old spellings stay for
# the one release it takes callers to move.
_proc_start_time = proc_start_time
_we_started = we_started
_terminate = terminate_group
_port_free = port_free
_accepting = accepting
_checkout = checkout_detached
age = _age
