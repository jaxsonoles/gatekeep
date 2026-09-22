"""Keeps a repository's default branch running and reachable on the tailnet.

A deployment is the one thing gatekeep runs that anyone on the tailnet can
open, so it is the narrowest thing to turn on: the owner, on the web, with
their PIN, and only after an admin has turned deployments on for the instance.
Once on it is the opposite of a preview — long-lived, brought back after a
reboot, redeployed whenever the branch moves — while keeping the preview's
load-bearing habits: a detached checkout that is replaced and never committed
to, the owner's own saved commands and nothing derived from the branch
(rule 13), and `BANNED_ENV` stripped before anything starts (rule 5).

Only the `Deployer` thread ever starts a process. The API writes intent
(`enabled`) and pokes it; every tick it *reconciles* each enabled row —
process alive? built from the branch's head? served on its port? — so one code
path covers a push, a merge, a crash and a reboot. A redeploy is blue/green:
the new copy boots on a fresh loopback port, the HTTPS port is re-pointed once
it answers, and only then is the old copy stopped. A push that does not boot
leaves the last good commit serving and says why.
"""
from __future__ import annotations

import re
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import apps, config, gitcmd, preview, tailnet
from .auth import Actor, audit
from .db import cursor, now, set_setting, setting

LIVE = ("starting", "running")

# The switch under Server. Once an admin has touched it, it wins; until then
# GATEKEEP_DEPLOY decides, so a fresh install boots with deployments off.
SETTING_ENABLED = "deploy.enabled"

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()
# The processes this gatekeep started, by pid. A crashed child keeps a /proc
# entry as a zombie until it is reaped, so it is polled here before /proc is
# consulted. Keyed by pid, not row: during a swap one row has two.
_children: dict[int, subprocess.Popen] = {}
# Set by disable() so a redeploy in flight for that row stops at its next
# checkpoint instead of finishing a boot nobody wants any more.
_cancels: dict[int, threading.Event] = {}
_deployer: Deployer | None = None

_LOOPBACK_TARGET = re.compile(r"^http://127\.0\.0\.1:(\d+)$")


# --------------------------------------------------------------------------- #
# the instance switch
# --------------------------------------------------------------------------- #

def instance_enabled(conn: sqlite3.Connection | None = None) -> bool:
    """Whether any deployment may start. Read on every tick, so a flip under
    Server takes effect within one poll and needs no restart. Off never stops
    what is already running: that is its owner's switch."""
    if conn is None:
        with cursor() as c:
            return instance_enabled(c)
    value = setting(conn, SETTING_ENABLED)
    if value == "":
        return config.DEPLOY_ENABLED
    return value == "1"


def set_instance_enabled(conn: sqlite3.Connection, actor: Actor, on: bool) -> None:
    set_setting(conn, SETTING_ENABLED, "1" if on else "0")
    audit(conn, actor, "server.deploy", detail="on" if on else "off")


def server_state(conn: sqlite3.Connection) -> dict[str, Any]:
    """What the Server page shows."""
    value = setting(conn, SETTING_ENABLED)
    count = conn.execute(
        "SELECT COUNT(*) FROM deployments WHERE enabled=1").fetchone()[0]
    problem = tailnet.preflight()
    name = ""
    if problem is None:
        try:
            name = tailnet.dns_name()
        except tailnet.TailnetError as exc:
            problem = str(exc)
    return {
        "enabled": instance_enabled(conn),
        "source": "setting" if value else "env",
        "env_default": config.DEPLOY_ENABLED,
        "count": count,
        "max": config.DEPLOY_MAX,
        "tailnet": {"ok": problem is None, "dns_name": name, "error": problem},
        "tsport_min": config.DEPLOY_TSPORT_MIN,
        "tsport_max": config.DEPLOY_TSPORT_MAX,
    }


def system_actor(owner_id: int) -> Actor:
    """Who a deploy is attributed to when nobody pressed anything. The
    authority was granted earlier, by the owner with their PIN, and that is
    audited; what the deployer does afterwards is bounded to one branch and
    one port (the same reasoning as `pipeline.system_actor`)."""
    return Actor(kind="system", id=0, name="deployer", user_id=owner_id)


# --------------------------------------------------------------------------- #
# paths, rows, locks
# --------------------------------------------------------------------------- #

def _under_deploy_dir(path: Path) -> bool:
    """Whether a path is one we built. Guards every removal (rule 10)."""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return config.DEPLOY_DIR.resolve() in resolved.parents


def _lock(repo_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(repo_id, threading.Lock())


def _cancel_for(row_id: int) -> threading.Event:
    with _locks_guard:
        return _cancels.setdefault(row_id, threading.Event())


def get(conn: sqlite3.Connection, repo_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM deployments WHERE repo_id=?", (repo_id,)).fetchone()


def _get_by_id(conn: sqlite3.Connection, row_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM deployments WHERE id=?", (row_id,)).fetchone()


def _set(row_id: int, **fields: Any) -> None:
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    with cursor() as conn:
        conn.execute(f"UPDATE deployments SET {cols} WHERE id=?",
                     (*fields.values(), row_id))


def _repo_for(repo_id: int) -> sqlite3.Row | None:
    with cursor() as conn:
        return conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo_id,)).fetchone()


def to_json(row: sqlite3.Row | None, owner_view: bool,
            reason: str | None = None) -> dict[str, Any]:
    """The reader's view is a status and, while it is running, the address.
    The owner also gets why, and what the switch would refuse."""
    if row is None:
        data: dict[str, Any] = {"enabled": False, "status": "off", "sha": "", "url": None}
    else:
        live = bool(row["enabled"]) and row["status"] == "running"
        data = {"enabled": bool(row["enabled"]), "status": row["status"],
                "sha": row["sha"], "url": row["url"] if live else None}
    if owner_view:
        data["reason"] = reason
        if row is not None:
            data.update({
                "detail": row["detail"], "tsport": row["tsport"],
                "address": row["url"] or None, "generation": row["generation"],
                "attempts": row["attempts"], "ready_at": row["ready_at"],
                "updated_at": row["updated_at"],
            })
        else:
            data.update({"detail": "", "tsport": None, "address": None,
                         "generation": 0, "attempts": 0, "ready_at": None,
                         "updated_at": None})
    return data


def refusal(conn: sqlite3.Connection, repo: sqlite3.Row) -> str | None:
    """Why the switch cannot be turned on right now, or None. Checked before
    the PIN is ever asked for, so a refusal never prompts."""
    if not instance_enabled(conn):
        return "deployments are off on this instance — an admin turns them on under Server"
    if not (repo["preview_cmd"] or "").strip():
        return "set a start command on the Preview tab first"
    try:
        git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    except gitcmd.GitError:
        return "the repository cannot be found on disk"
    if not git_dir.exists() or gitcmd.is_empty(git_dir):
        return "there is nothing to deploy — the repository is empty"
    return _room_refusal(conn, repo["id"])


def instance_refusal(conn: sqlite3.Connection) -> str | None:
    """The part of `refusal` that is about this server and not one repository,
    for a repository that does not exist yet: creating one with the switch on
    decides here, before anything touches the disk, whether it will be
    deployed or created with a sentence saying why not."""
    if not instance_enabled(conn):
        return "deployments are off on this instance — an admin turns them on under Server"
    return _room_refusal(conn, None)


def _room_refusal(conn: sqlite3.Connection, repo_id: int | None) -> str | None:
    others = conn.execute(
        "SELECT COUNT(*) FROM deployments WHERE enabled=1 AND repo_id != ?",
        (repo_id or 0,)).fetchone()[0]
    if others >= config.DEPLOY_MAX:
        return (f"{others} deployments are running on this instance "
                f"(the cap is {config.DEPLOY_MAX}) — turn one off first")
    return tailnet.preflight()


# --------------------------------------------------------------------------- #
# the switch
# --------------------------------------------------------------------------- #

def _allocate_tsport(conn: sqlite3.Connection, keep: int | None) -> int:
    """An HTTPS port no enabled row holds and nothing else is served on. The
    second half matters after a database reset: a `--bg` entry from the last
    install still forwards its port, and reusing it would splice a stranger's
    address onto this app."""
    taken = {r["tsport"] for r in conn.execute(
        "SELECT tsport FROM deployments WHERE enabled=1 AND tsport IS NOT NULL")}
    if keep is not None and keep in taken:
        # Already this row's: turning an enabled deployment on again keeps it.
        return keep
    served = tailnet.serve_targets()
    for port in range(config.DEPLOY_TSPORT_MIN, config.DEPLOY_TSPORT_MAX + 1):
        if port not in taken and port not in served:
            return port
    raise RuntimeError(
        f"no free HTTPS port in {config.DEPLOY_TSPORT_MIN}-{config.DEPLOY_TSPORT_MAX}")


def _target_port(target: str) -> int:
    m = _LOOPBACK_TARGET.match(target or "")
    return int(m.group(1)) if m else -1


def enable(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor) -> sqlite3.Row:
    """Turn the switch on. Writes intent and wakes the deployer; nothing is
    started on the request thread."""
    existing = get(conn, repo["id"])
    tsport = _allocate_tsport(conn, existing["tsport"] if existing else None)
    url = f"https://{tailnet.dns_name()}:{tsport}"
    ts = now()
    conn.execute(
        """INSERT INTO deployments (repo_id, enabled, status, detail, tsport, url,
                                    enabled_by, created_at, updated_at)
           VALUES (?, 1, 'starting', '', ?, ?, ?, ?, ?)
           ON CONFLICT(repo_id) DO UPDATE SET
             enabled=1, status='starting', detail='', failed_sha='', attempts=0,
             tsport=excluded.tsport, url=excluded.url, enabled_by=excluded.enabled_by,
             updated_at=excluded.updated_at""",
        (repo["id"], tsport, url, actor.user_id, ts, ts))
    row = get(conn, repo["id"])
    _cancel_for(row["id"]).clear()
    audit(conn, actor, "repo.deploy", repo["id"], f"on :{tsport}")
    poke()
    return row


def disable(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor,
            detail: str = "turned off") -> sqlite3.Row | None:
    """Turn the switch off: stop the process, take the port off the tailnet,
    remove the checkout. Synchronous, because the person expects it done when
    the button returns. Idempotent."""
    row = get(conn, repo["id"])
    if row is None:
        return None
    if not row["enabled"] and row["status"] == "off":
        return row
    _cancel_for(row["id"]).set()
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    # The lock waits for a redeploy in flight to notice the cancel and let go.
    with _lock(repo["id"]):
        with cursor() as c:
            fresh = _get_by_id(c, row["id"]) or row
        _stop_process(fresh)
        if fresh["tsport"] is not None:
            try:
                tailnet.serve_clear(fresh["tsport"])
            except tailnet.TailnetError as exc:
                print(f"[gatekeep] deploy: could not clear :{fresh['tsport']}: {exc}")
        _teardown_all(git_dir, row["id"])
        conn.execute(
            """UPDATE deployments SET enabled=0, status='off', detail=?, pid=NULL,
                      start_time=NULL, port=NULL, tsport=NULL, url='', worktree='',
                      log_path='', failed_sha='', attempts=0, updated_at=?
               WHERE id=?""", (detail, now(), row["id"]))
    audit(conn, actor, "repo.deploy", repo["id"], "off")
    audit(conn, system_actor(repo["owner_id"]), "deploy.stop", repo["id"], detail)
    return get(conn, repo["id"])


def redeploy_now(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor) -> sqlite3.Row | None:
    """Build and start the head again, whatever happened last time. Clearing
    `sha` is what makes the next tick see a branch that moved."""
    row = get(conn, repo["id"])
    if row is None or not row["enabled"]:
        return row
    conn.execute(
        """UPDATE deployments SET sha='', failed_sha='', attempts=0, detail='',
                  updated_at=? WHERE id=?""", (now(), row["id"]))
    audit(conn, actor, "deploy.redeploy", repo["id"], "requested")
    poke()
    return get(conn, repo["id"])


def after_push(conn: sqlite3.Connection, repo: sqlite3.Row, changed: list[str]) -> None:
    """Called by whatever moved a ref — a push, a merge. The deployer follows
    the *ref*, not the pusher: whoever may move the default branch gets
    deployed. All this does is make the next tick now."""
    wanted = {repo["default_branch"], f"refs/heads/{repo['default_branch']}"}
    if not wanted.intersection(changed):
        return
    row = get(conn, repo["id"])
    if row is not None and row["enabled"]:
        poke()


def poke() -> None:
    if _deployer is not None:
        _deployer.poke()


def install(deployer: Deployer | None) -> None:
    global _deployer
    _deployer = deployer


# --------------------------------------------------------------------------- #
# reconciling
# --------------------------------------------------------------------------- #

def sweep() -> int:
    """One tick: converge every enabled row, then clear what nothing owns.
    Returns how many rows were started or restarted. Tests call this by hand."""
    if not instance_enabled():
        return 0
    with cursor() as conn:
        rows = conn.execute(
            "SELECT * FROM deployments WHERE enabled=1 ORDER BY id").fetchall()
    try:
        targets: dict[int, str] | None = tailnet.serve_targets()
    except tailnet.TailnetError as exc:
        targets = None
        if rows:
            print(f"[gatekeep] deploy: {exc}")
    changed = 0
    for row in rows:
        with _lock(row["repo_id"]):
            try:
                changed += int(_converge(row, targets))
            except Exception as exc:                 # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] deploy #{row['id']}: {exc}")
    _clear_orphans(rows, targets)
    return changed


def _converge(row: sqlite3.Row, targets: dict[int, str] | None) -> bool:
    repo = _repo_for(row["repo_id"])
    if repo is None:
        return False
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    if not git_dir.exists() or gitcmd.is_empty(git_dir):
        _mark_failed(row, "there is nothing to deploy — the repository is empty")
        return False
    try:
        head = gitcmd.resolve(git_dir, repo["default_branch"])
    except gitcmd.GitError:
        _mark_failed(row, f"the default branch '{repo['default_branch']}' does not exist")
        return False

    alive = _alive(row)
    at_head = alive and bool(row["sha"]) and row["sha"] == head
    if at_head:
        if row["status"] == "running":
            _ensure_serve(row, targets)
            # Up for a whole boot window: whatever failed earlier at this
            # commit was not this copy's doing, so the strike count goes.
            if row["attempts"] and preview.age(row["ready_at"]) > config.DEPLOY_BOOT_SECONDS:
                _set(row["id"], failed_sha="", attempts=0)
            return False
        # 'starting' left by a gatekeep restart mid-boot. If it got there on
        # its own, adopt it; otherwise the deploy below replaces it.
        if preview.accepting(row["port"]):
            try:
                tailnet.serve_set(row["tsport"], row["port"])
            except tailnet.TailnetError as exc:
                _set(row["id"], detail=str(exc))
                return False
            _set(row["id"], status="running", ready_at=now(), detail="")
            return True

    strikes_out = row["failed_sha"] == head and row["attempts"] >= config.DEPLOY_RESTARTS
    if strikes_out:
        # Waits for the branch to move. The detail already says why.
        return False
    if not alive and row["status"] == "running" and row["sha"] == head:
        # It was up and died on its own. That counts as a strike at this
        # commit, or a crash loop would restart it forever.
        attempts = row["attempts"] + 1 if row["failed_sha"] == head else 1
        if attempts >= config.DEPLOY_RESTARTS:
            _set(row["id"], status="failed", failed_sha=head, attempts=attempts,
                 pid=None, start_time=None, port=None,
                 detail=f"stopped on its own {attempts} times at {head[:7]} — "
                        f"waiting for a push")
            return False
        _set(row["id"], failed_sha=head, attempts=attempts,
             detail="the process stopped on its own — restarting")
        with cursor() as conn:
            row = _get_by_id(conn, row["id"]) or row
    _deploy(row, repo, git_dir, head, previous=row if alive else None)
    return True


def _alive(row: sqlite3.Row) -> bool:
    child = _children.get(row["pid"]) if row["pid"] else None
    if child is not None and child.poll() is not None:
        _children.pop(row["pid"], None)
        return False
    return preview.we_started(row)


def _ensure_serve(row: sqlite3.Row, targets: dict[int, str] | None) -> None:
    """Re-assert the serve entry only when it is missing or points elsewhere —
    a `--bg` entry survives reboots on its own, so this is usually a no-op."""
    if targets is None:
        return
    expected = f"http://127.0.0.1:{row['port']}"
    if targets.get(row["tsport"]) == expected:
        return
    try:
        tailnet.serve_set(row["tsport"], row["port"])
        if row["detail"]:
            _set(row["id"], detail="")
    except tailnet.TailnetError as exc:
        _set(row["id"], detail=str(exc))


# --------------------------------------------------------------------------- #
# deploying
# --------------------------------------------------------------------------- #

def _allocate_port(reserved: set[int]) -> int:
    with cursor() as conn:
        taken = {r["port"] for r in conn.execute(
            "SELECT port FROM deployments WHERE port IS NOT NULL")}
    taken |= reserved
    for port in range(config.DEPLOY_PORT_MIN, config.DEPLOY_PORT_MAX + 1):
        if port not in taken and preview.port_free(port):
            return port
    raise RuntimeError(
        f"no free port in {config.DEPLOY_PORT_MIN}-{config.DEPLOY_PORT_MAX}")


def _wait(proc: subprocess.Popen, seconds: float, cancel: threading.Event) -> int | None:
    """The exit code, or None on timeout or cancel."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not cancel.is_set():
        code = proc.poll()
        if code is not None:
            return code
        time.sleep(0.25)
    return None


def _wide_bound(port: int) -> str | None:
    """The tailnet address the app also answers on, if it ignored $HOST and
    bound every interface. Such an app is reachable on the LAN at the raw port,
    around Tailscale's TLS, so it is stopped rather than served."""
    try:
        ips = tailnet.self_ips()
    except tailnet.TailnetError:
        return None
    for ip in ips:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                if sock.connect_ex((ip, port)) == 0:
                    return ip
        except OSError:
            continue
    return None


def _deploy(row: sqlite3.Row, repo: sqlite3.Row, git_dir: Path, head: str,
            previous: sqlite3.Row | None) -> None:
    """Build and start `head` beside whatever is running, then swap."""
    gen = row["generation"] + 1
    worktree = config.DEPLOY_DIR / f"deploy-{row['id']}-{gen}"
    log_path = config.DEPLOY_DIR / f"deploy-{row['id']}-{gen}.log"
    cancel = _cancel_for(row["id"])
    try:
        port = _allocate_port({previous["port"]} if previous and previous["port"] else set())
    except RuntimeError as exc:
        _fail(row, head, str(exc), keep_old=previous is not None)
        return

    if previous is not None:
        _set(row["id"], detail=f"redeploying {head[:7]}")
    else:
        _set(row["id"], status="starting", detail=f"starting {head[:7]}")

    try:
        preview.checkout_detached(git_dir, worktree, head)
    except RuntimeError as exc:
        _fail(row, head, str(exc), keep_old=previous is not None)
        return

    def give_up(message: str, proc: subprocess.Popen | None = None) -> None:
        if proc is not None and proc.poll() is None:
            preview.terminate_group(proc.pid)
        _teardown(git_dir, worktree)
        if not cancel.is_set():
            _fail(row, head, message, keep_old=previous is not None)

    try:
        log = log_path.open("wb", buffering=0)
    except OSError as exc:
        give_up(f"could not open a log file: {exc}")
        return

    env = preview.preview_env(port)
    env["GATEKEEP_DEPLOY"] = "1"
    env["GATEKEEP_DEPLOY_URL"] = row["url"]
    # The owner's own saved commands and nothing else reach the shell: the
    # branch being deployed had no say in either (rule 13).
    setup = (repo["setup_cmd"] or "").strip()
    command = (repo["preview_cmd"] or "").strip()
    try:
        if setup:
            log.write(f"$ {setup}\n".encode())
            try:
                proc = subprocess.Popen(
                    setup, cwd=str(worktree), env=env, shell=True, stdout=log,
                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True)
            except OSError as exc:
                give_up(f"could not start the setup command: {exc}")
                return
            code = _wait(proc, config.DEPLOY_SETUP_SECONDS, cancel)
            if code is None:
                give_up(f"the setup command did not finish in "
                        f"{config.DEPLOY_SETUP_SECONDS}s", proc)
                return
            if code != 0:
                give_up(f"the setup command failed — exit {code}")
                return
        if not command:
            give_up("this repository has no start command")
            return
        log.write(f"$ {command}\n".encode())
        # The app's secrets and data folder reach the start command only, never
        # the setup before it (rule 30).
        with cursor() as conn:
            env = {**env, **apps.deploy_env(conn, repo)}
        try:
            proc = subprocess.Popen(
                command, cwd=str(worktree), env=env, shell=True, stdout=log,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True)
        except OSError as exc:
            give_up(f"could not start the command: {exc}")
            return
    finally:
        # The child holds its own descriptor; ours would only keep the file
        # open for as long as the deployer thread lives.
        log.close()

    deadline = time.monotonic() + config.DEPLOY_BOOT_SECONDS
    while True:
        if cancel.is_set():
            give_up("cancelled", proc)
            return
        code = proc.poll()
        if code is not None:
            give_up(f"the start command exited (code {code}) before it opened port {port}")
            return
        if preview.accepting(port):
            break
        if time.monotonic() > deadline:
            give_up(f"nothing on port {port} after {config.DEPLOY_BOOT_SECONDS}s — "
                    f"the start command must bind $PORT on $HOST", proc)
            return
        time.sleep(0.25)

    wide = _wide_bound(port)
    if wide:
        give_up(f"the app answers on {wide}:{port} as well as loopback — it ignored "
                f"$HOST and bound every interface; bind $HOST", proc)
        return

    try:
        tailnet.serve_set(row["tsport"], port)
    except tailnet.TailnetError as exc:
        tailnet.forget()
        give_up(str(exc), proc)
        return

    # A copy that survived an earlier strike at this commit keeps the count
    # until it has stayed up for a boot window (see _converge).
    keep_strikes = row["failed_sha"] == head
    with cursor() as conn:
        conn.execute(
            """UPDATE deployments
                  SET status='running', sha=?, port=?, pid=?, start_time=?, generation=?,
                      worktree=?, log_path=?, ready_at=?, updated_at=?, detail='',
                      failed_sha=CASE WHEN ? THEN failed_sha ELSE '' END,
                      attempts=CASE WHEN ? THEN attempts ELSE 0 END
                WHERE id=?""",
            (head, port, proc.pid, preview.proc_start_time(proc.pid), gen,
             str(worktree), str(log_path), now(), now(), int(keep_strikes),
             int(keep_strikes), row["id"]))
        actor = system_actor(repo["owner_id"])
        if previous is None:
            audit(conn, actor, "deploy.start", repo["id"], f"{head[:7]} on :{row['tsport']}")
        else:
            audit(conn, actor, "deploy.redeploy", repo["id"],
                  f"{(previous['sha'] or '')[:7] or 'previous'} -> {head[:7]}")
    _children[proc.pid] = proc

    if previous is not None:
        _stop_process(previous)
        if previous["worktree"]:
            _teardown(git_dir, Path(previous["worktree"]))
        if previous["log_path"] and previous["log_path"] != str(log_path):
            _unlink(Path(previous["log_path"]))


def _fail(row: sqlite3.Row, head: str, message: str, keep_old: bool) -> None:
    attempts = row["attempts"] + 1 if row["failed_sha"] == head else 1
    if keep_old:
        was = (row["sha"] or "")[:7] or "the previous copy"
        detail = f"still serving {was} — {head[:7]} did not start: {message}"
        _set(row["id"], failed_sha=head, attempts=attempts, detail=detail[:1000])
    else:
        _set(row["id"], status="failed", failed_sha=head, attempts=attempts,
             detail=message[:1000], pid=None, start_time=None, port=None)
    with cursor() as conn:
        repo = conn.execute("SELECT owner_id FROM repos WHERE id=?",
                            (row["repo_id"],)).fetchone()
        if repo is not None:
            audit(conn, system_actor(repo["owner_id"]), "deploy.failed", row["repo_id"],
                  f"{head[:7]}: {message[:200]}")


def _mark_failed(row: sqlite3.Row, message: str) -> None:
    if row["status"] == "failed" and row["detail"] == message:
        return
    _stop_process(row)
    _set(row["id"], status="failed", detail=message, pid=None, start_time=None, port=None)


# --------------------------------------------------------------------------- #
# stopping and cleaning up
# --------------------------------------------------------------------------- #

def _stop_process(row: sqlite3.Row) -> None:
    child = _children.pop(row["pid"], None) if row["pid"] else None
    if child is not None:
        if child.poll() is None:
            preview.terminate_group(child.pid)
            child.wait(timeout=10)
        return
    if preview.we_started(row):
        preview.terminate_group(row["pid"])


def _teardown(git_dir: Path | None, worktree: Path) -> None:
    if git_dir is not None and git_dir.exists():
        subprocess.run(
            ["git", "--git-dir", str(git_dir), "worktree", "remove", "--force",
             str(worktree)], capture_output=True, check=False)
    if _under_deploy_dir(worktree):
        shutil.rmtree(worktree, ignore_errors=True)
    if git_dir is not None and git_dir.exists():
        subprocess.run(["git", "--git-dir", str(git_dir), "worktree", "prune"],
                       capture_output=True, check=False)


def _teardown_all(git_dir: Path | None, row_id: int) -> None:
    """Every generation this row ever built, whichever the row names now."""
    for path in sorted(config.DEPLOY_DIR.glob(f"deploy-{row_id}-*")):
        if path.is_dir():
            _teardown(git_dir, path)
        else:
            _unlink(path)


def _unlink(path: Path) -> None:
    if _under_deploy_dir(path):
        try:
            path.unlink()
        except OSError:
            pass


def _clear_orphans(rows: list[sqlite3.Row], targets: dict[int, str] | None) -> None:
    """Serve entries and checkouts nothing owns: a deleted repository cascades
    its row away without reaching the tailnet or the disk. Only entries inside
    both of gatekeep's own port ranges are touched — never gatekeep's own `/`
    or anything a person set up by hand."""
    owned = {r["tsport"] for r in rows if r["tsport"] is not None}
    if targets:
        for tsport, target in targets.items():
            if tsport in owned:
                continue
            if not (config.DEPLOY_TSPORT_MIN <= tsport <= config.DEPLOY_TSPORT_MAX):
                continue
            if not (config.DEPLOY_PORT_MIN <= _target_port(target) <= config.DEPLOY_PORT_MAX):
                continue
            try:
                tailnet.serve_clear(tsport)
            except tailnet.TailnetError as exc:
                print(f"[gatekeep] deploy: could not clear :{tsport}: {exc}")
    # An enabled row cleans up after its own generations as it swaps them;
    # only what belongs to no enabled row is a leftover.
    ids = {r["id"] for r in rows}
    for path in config.DEPLOY_DIR.glob("deploy-*"):
        m = re.match(r"^deploy-(\d+)-\d+(\.log)?$", path.name)
        if not m or int(m.group(1)) in ids:
            continue
        if path.is_dir():
            _teardown(None, path)
        else:
            _unlink(path)


# --------------------------------------------------------------------------- #
# the thread
# --------------------------------------------------------------------------- #

class Deployer:
    """One daemon thread that keeps every enabled deployment converged.

    Stopping it leaves the apps running on purpose: `start_new_session` means
    they survive gatekeep, and a restart for an update should not bounce every
    tool on the tailnet. The first sweep after boot adopts each live process
    by pid and start time, and restarts the ones a reboot took with it.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="gatekeep-deployer",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def poke(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                sweep()
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] deployer error: {exc}")
            if self._wake.wait(config.DEPLOY_POLL_SECONDS):
                self._wake.clear()
                # A poke arrives from a request whose write may not have
                # committed yet; a moment's grace saves an empty tick.
                time.sleep(0.5)
