"""Each account's own Claude Code: is it there, is it signed in, and fixing both.

Everything here runs *as the account* (hostaccount), so "installed" means
installed in that account's home and "signed in" means that account's login —
the one its runs will spend. Nothing is ever read from, or written to, gatekeep's
own Claude Code on somebody else's behalf.

Signing in is the CLI's own flow, relayed. `claude auth login` prints a URL and
waits for the code the sign-in page hands back; gatekeep shows the URL, takes the
code from the person who opened it, and writes it to the process. gatekeep never
sees a credential — only a one-time code that is useless without the PKCE
verifier the CLI is holding.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from . import config, hostaccount
from .hostaccount import HostAccount

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_URL = re.compile(r"https://\S+")
# What the sign-in page hands back: the code, optionally `#state`.
CODE_RE = re.compile(r"^[A-Za-z0-9._~#-]{8,1024}$")

STATUS_TTL_SECONDS = 20


def subscription_problem(auth: dict[str, Any] | None) -> str | None:
    """Why this login may not drive gatekeep's runs, or None if it may.

    Rule 5 is subscription auth only. Stripping ANTHROPIC_* from the environment
    covers a key that is exported; this covers the one `claude auth login
    --console` stores in the account's own config, which no environment scrub
    would ever see.
    """
    if not auth or not auth.get("loggedIn"):
        return "Claude Code is not signed in on this account"
    provider = str(auth.get("apiProvider") or "")
    method = str(auth.get("authMethod") or "")
    if provider and provider != "firstParty":
        return f"Claude Code is set up for {provider}, not a Claude subscription"
    if method in ("", "none") or "api" in method.lower() or "console" in method.lower():
        return (f"Claude Code is signed in with {method or 'an unknown method'}, "
                f"not a Claude subscription — gatekeep never runs on an API key")
    return None


_status_lock = threading.Lock()
_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def status(account: HostAccount, fresh: bool = False) -> dict[str, Any]:
    with _status_lock:
        cached = _status_cache.get(account.name)
    if cached and not fresh and time.monotonic() - cached[0] < STATUS_TTL_SECONDS:
        return cached[1]

    out: dict[str, Any] = {"installed": False, "version": "", "path": "",
                           "signed_in": False, "email": "", "subscription": "",
                           "auth_method": "", "ready": False, "problem": ""}
    try:
        proc = hostaccount.run_op(account, "claude-status", config.AGENT_CLI, timeout=90)
        found = json.loads(proc.stdout or b"null") if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        found = None
    if found is None:
        out["problem"] = "gatekeep could not ask this account's Claude Code anything"
    else:
        auth = found.get("auth") or {}
        out.update(installed=bool(found.get("installed")),
                   version=found.get("version") or "", path=found.get("path") or "",
                   signed_in=bool(auth.get("loggedIn")),
                   email=auth.get("email") or "",
                   subscription=auth.get("subscriptionType") or "",
                   auth_method=auth.get("authMethod") or "")
        if not out["installed"]:
            out["problem"] = "Claude Code is not installed on this account"
        else:
            out["problem"] = subscription_problem(auth) or ""
        out["ready"] = out["installed"] and not out["problem"]
    with _status_lock:
        _status_cache[account.name] = (time.monotonic(), out)
    return out


def invalidate(account: HostAccount) -> None:
    with _status_lock:
        _status_cache.pop(account.name, None)
        _inspect_cache.pop(account.name, None)


INSPECT_TTL_SECONDS = 60
_inspect_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def inspect(account: HostAccount, fresh: bool = False) -> dict[str, Any]:
    """Everything the Server agent page shows about an account's Claude Code.

    One hostside op, cached longer than `status` because it lists MCP servers
    (each is health-checked) and reads the account's transcripts. The op is
    what reads the account's login; this side only ever sees the numbers it
    returns, and picks the auth fields the status endpoint already shows rather
    than passing the CLI's block through.
    """
    with _status_lock:
        cached = _inspect_cache.get(account.name)
    if cached and not fresh and time.monotonic() - cached[0] < INSPECT_TTL_SECONDS:
        return cached[1]

    out: dict[str, Any] = {"ok": False, "problem": "", "at": _now(),
                           "status": None, "usage": None, "mcp": None, "plugins": None,
                           "settings": None, "files": None, "sessions": None}
    try:
        proc = hostaccount.run_op(account, "claude-inspect", config.AGENT_CLI,
                                  config.CLAUDE_OAUTH_API, str(config.CLAUDE_SESSION_DAYS),
                                  timeout=180)
        found = json.loads(proc.stdout or b"null") if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        found = None
    if found is None:
        out["problem"] = "gatekeep could not ask this account's Claude Code anything"
    else:
        auth = found.get("auth") or {}
        status = {"installed": bool(found.get("installed")),
                  "version": found.get("version") or "", "path": found.get("path") or "",
                  "signed_in": bool(auth.get("loggedIn")),
                  "email": auth.get("email") or "",
                  "subscription": auth.get("subscriptionType") or "",
                  "auth_method": auth.get("authMethod") or "",
                  "api_provider": auth.get("apiProvider") or "",
                  "organization": auth.get("orgName") or "",
                  "config_dir": auth.get("configDirectory") or "",
                  "problem": ""}
        if not status["installed"]:
            status["problem"] = "Claude Code is not installed on this account"
        else:
            status["problem"] = subscription_problem(auth) or ""
        status["ready"] = status["installed"] and not status["problem"]
        sessions = found.get("sessions") or {}
        models = sessions.get("models") or {}
        sessions["models"] = {k: v for k, v in models.items() if not k.startswith("<")}
        out.update(ok=True, status=status, usage=found.get("usage"), mcp=found.get("mcp"),
                   plugins=found.get("plugins"), settings=found.get("settings"),
                   files=found.get("files"), sessions=sessions)
    with _status_lock:
        _inspect_cache[account.name] = (time.monotonic(), out)
    return out


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def readiness_problem(account: HostAccount) -> str | None:
    """Checked before a run or an answer spends anything. Always fresh: a run
    that starts on a stale "signed in" fails later and less clearly."""
    if not hostaccount.can_act_as(account):
        return hostaccount.not_permitted(account)
    found = status(account, fresh=True)
    if found["ready"]:
        return None
    return (f"{found['problem']} ({account.name}). Open Account → Claude Code in "
            f"gatekeep to fix it.")


# --------------------------------------------------------------------------- #
# install and sign-in jobs
# --------------------------------------------------------------------------- #

@dataclass
class Job:
    kind: str                         # install | login
    account: str
    proc: subprocess.Popen
    started: float = field(default_factory=time.monotonic)
    lines: list[str] = field(default_factory=list)
    url: str = ""
    state: str = "running"            # running | done | failed | cancelled
    exit_code: int | None = None
    code_sent: bool = False

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "state": self.state, "url": self.url,
                "exit_code": self.exit_code, "code_sent": self.code_sent,
                "output": "\n".join(self.lines[-200:])}


_jobs_lock = threading.Lock()
_jobs: dict[tuple[str, str], Job] = {}


def _follow(job: Job, account: HostAccount) -> None:
    assert job.proc.stdout is not None
    try:
        for raw in job.proc.stdout:
            line = _ANSI.sub("", raw).rstrip()
            if not line:
                continue
            if job.kind == "login" and not job.url:
                found = _URL.search(line)
                if found:
                    job.url = found.group(0)
                    # The URL is shown as a link on its own; the log need not
                    # repeat a line this long.
                    line = "Sign-in link ready."
            job.lines.append(line[:2000])
    except (OSError, ValueError):
        pass
    code = job.proc.wait()
    job.exit_code = code
    if job.state == "running":
        job.state = ("done" if code == 0
                     else "cancelled" if code == hostaccount.EXIT_STOPPED else "failed")
    invalidate(account)


def job(account: HostAccount, kind: str) -> Job | None:
    with _jobs_lock:
        return _jobs.get((account.name, kind))


def _start(account: HostAccount, kind: str, argv: list[str], timeout: int,
           stdin_mode: str) -> Job:
    with _jobs_lock:
        existing = _jobs.get((account.name, kind))
        if existing and existing.state == "running":
            return existing
        proc = hostaccount.popen(account, argv, cwd="~", timeout=timeout,
                                 stdin_mode=stdin_mode, merge_stderr=True)
        started = Job(kind=kind, account=account.name, proc=proc)
        _jobs[(account.name, kind)] = started
    threading.Thread(target=_follow, args=(started, account), daemon=True,
                     name=f"gatekeep-claude-{kind}-{account.name}").start()
    return started


def install_command() -> list[str]:
    url = config.CLAUDE_INSTALL_URL
    return ["/bin/bash", "-c",
            f"set -o pipefail; (curl -fsSL {url} || wget -qO- {url}) | bash"]


def start_install(account: HostAccount) -> Job:
    return _start(account, "install", install_command(),
                  config.CLAUDE_INSTALL_SECONDS, "null")


def start_login(account: HostAccount, wait: float = 20) -> Job:
    """Start the CLI's sign-in and wait until it has printed its link."""
    started = _start(account, "login", [config.AGENT_CLI, "auth", "login", "--claudeai"],
                     config.CLAUDE_LOGIN_SECONDS, "relay")
    deadline = time.monotonic() + wait
    while not started.url and started.state == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
    return started


def submit_code(account: HostAccount, code: str, wait: float = 90) -> Job | None:
    found = job(account, "login")
    if found is None or found.state != "running" or found.code_sent:
        return found
    assert found.proc.stdin is not None
    try:
        found.proc.stdin.write(code.strip() + "\n")
        found.proc.stdin.flush()
    except OSError:
        pass
    found.code_sent = True
    # stdin stays open while the CLI trades the code: closing it is the stop
    # button, and pressing that now would kill the exchange half way.
    try:
        found.proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        found.state = "failed"
        found.lines.append("No answer from Claude Code after the code was sent.")
        hostaccount.release(found.proc)
    deadline = time.monotonic() + 5
    while found.exit_code is None and time.monotonic() < deadline:
        time.sleep(0.05)
    invalidate(account)
    return found


def cancel(account: HostAccount, kind: str) -> Job | None:
    found = job(account, kind)
    if found is not None and found.state == "running":
        found.state = "cancelled"
        hostaccount.release(found.proc)
    return found


def forget() -> None:
    """Stop every job and drop every cached status. For tests and shutdown."""
    with _jobs_lock:
        running = list(_jobs.values())
        _jobs.clear()
    for found in running:
        if found.state == "running":
            found.state = "cancelled"
            hostaccount.release(found.proc, grace=5)
    with _status_lock:
        _status_cache.clear()
        _inspect_cache.clear()
