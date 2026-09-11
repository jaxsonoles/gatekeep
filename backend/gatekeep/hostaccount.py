"""Accounts on the server gatekeep runs on, and acting as one.

Under GATEKEEP_AUTH=system a gatekeep login *is* an account here. Two things follow,
and this module is both of them:

* **Signing in is the server's decision.** The password is checked by PAM, the
  same stack `login` uses, so an expired or locked account is refused here too.
* **A run spends its owner's Claude Code, not gatekeep's.** Anything gatekeep starts
  on an account's behalf runs as that account, with that account's HOME and
  that account's login.

gatekeep never runs as root to do this (main.py refuses to). For the account it
runs as, nothing is needed. For anyone else it uses `sudo -n -u`, allowed by
deploy/sudoers.gatekeep for members of one group — which is the whole of the
authority it gains: acting as the people who may sign in to it, never as root.
Every such command runs `hostside.py`, which re-checks what it is asked to do
from the account's side.
"""
from __future__ import annotations

import grp
import hashlib
import os
import pwd
import re
import secrets
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config

# Usernames become URL segments and repo store directories, so a server account
# whose name does not fit gatekeep's alphabet cannot become a gatekeep account.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,38}$")

HOSTSIDE_SOURCE = (Path(__file__).parent / "hostside.py").read_text(encoding="utf-8")

# Mirrors hostside's exit codes; that file cannot import this one.
EXIT_BAD_PASSWORD = 10
EXIT_STOPPED = 130


class AccountError(Exception):
    """Something about the account, said in words a person can act on."""


@dataclass(frozen=True)
class HostAccount:
    name: str
    uid: int
    gid: int
    home: str
    shell: str

    @property
    def cache(self) -> Path:
        return Path(self.home) / ".cache" / "gatekeep"

    def as_json(self) -> dict[str, Any]:
        return {"name": self.name, "uid": self.uid, "home": self.home,
                "self": is_self(self)}


def _from_pwd(entry: pwd.struct_passwd) -> HostAccount:
    return HostAccount(entry.pw_name, entry.pw_uid, entry.pw_gid,
                       entry.pw_dir, entry.pw_shell)


def lookup(name: str) -> HostAccount | None:
    if not NAME_RE.match(name or ""):
        return None
    try:
        return _from_pwd(pwd.getpwnam(name))
    except KeyError:
        return None


def process_account() -> HostAccount:
    return _from_pwd(pwd.getpwuid(os.getuid()))


def is_self(account: HostAccount) -> bool:
    return account.uid == os.getuid()


def groups_of(account: HostAccount) -> set[str]:
    names = set()
    try:
        gids = os.getgrouplist(account.name, account.gid)
    except OSError:
        gids = [account.gid]
    for gid in gids:
        try:
            names.add(grp.getgrgid(gid).gr_name)
        except KeyError:
            pass
    return names


def refusal(account: HostAccount) -> str | None:
    """Why this account may not sign in to gatekeep, or None if it may."""
    if account.uid == 0:
        return "root does not sign in to gatekeep"
    if account.uid < config.MIN_UID or account.uid == 65534:
        return "system accounts do not sign in to gatekeep"
    if account.shell.endswith(("/nologin", "/false")):
        return "this account is not allowed to log in to the server"
    if config.ALLOWED_GROUP and config.ALLOWED_GROUP not in groups_of(account):
        return f"only members of the '{config.ALLOWED_GROUP}' group may sign in"
    return None


def is_admin(account: HostAccount) -> bool:
    return bool(groups_of(account) & set(config.ADMIN_GROUPS))


# --------------------------------------------------------------------------- #
# acting as an account
# --------------------------------------------------------------------------- #

def account_env(account: HostAccount, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a command gets when it runs as `account`.

    For the account gatekeep runs as, gatekeep's own environment minus the variables
    that would switch the CLI off subscription auth — what runs have always
    had. For anyone else it is built from nothing: gatekeep's environment is not
    theirs to see, and a variable carried across is how one account's
    credentials end up in another's process.
    """
    from .worker import BANNED_ENV       # the one list (rule 5); worker imports us

    local_bin = f"{account.home}/.local/bin"
    if is_self(account):
        env = {k: v for k, v in os.environ.items() if k not in BANNED_ENV}
        path = env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
        if local_bin not in path.split(":"):
            env["PATH"] = f"{path}:{local_bin}"
    else:
        env = {"HOME": account.home, "USER": account.name,
               "LOGNAME": account.name, "SHELL": account.shell or "/bin/sh",
               "PATH": f"{local_bin}:/usr/local/bin:/usr/bin:/bin",
               "LANG": os.environ.get("LANG", "C.UTF-8"), "TERM": "dumb"}
    env.update(extra or {})
    return env


def command(account: HostAccount, op: str, *args: str,
            extra_env: dict[str, str] | None = None) -> tuple[list[str], dict[str, str]]:
    """(argv, env) that runs one hostside op as `account`."""
    env = account_env(account, extra_env)
    inner = [config.HOST_PYTHON, "-I", "-c", HOSTSIDE_SOURCE, op, *args]
    if is_self(account):
        return inner, env
    # env -i on the far side of sudo, so what the op sees is exactly `env`
    # whatever sudo's own env_reset happens to keep.
    argv = [config.SUDO_BIN, "-n", "-u", account.name, "--",
            "/usr/bin/env", "-i", *(f"{k}={v}" for k, v in env.items()), *inner]
    return argv, {"PATH": "/usr/local/bin:/usr/bin:/bin"}


def run_op(account: HostAccount, op: str, *args: str, input: bytes | None = None,
           timeout: float = 120, extra_env: dict[str, str] | None = None
           ) -> subprocess.CompletedProcess:
    argv, env = command(account, op, *args, extra_env=extra_env)
    return subprocess.run(argv, env=env, input=input, capture_output=True,
                          timeout=timeout, cwd="/", check=False)


def popen(account: HostAccount, argv: list[str], *, cwd: str, timeout: float,
          stdin_mode: str = "null", merge_stderr: bool = False,
          extra_env: dict[str, str] | None = None) -> subprocess.Popen:
    """Start `argv` as `account` under hostside's supervisor.

    stdin is left as a pipe that the caller holds open: closing it is how the
    process is stopped (see `release`). The returned Popen is marked so that
    worker._kill_group knows not to try signalling it.
    """
    full, env = command(account, "run", cwd, str(int(timeout)), stdin_mode, *argv,
                        extra_env=extra_env)
    proc = subprocess.Popen(
        full, env=env, cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        text=True, errors="replace", bufsize=1, start_new_session=True)
    proc.gatekeep_supervised = True  # type: ignore[attr-defined]
    return proc


def release(proc: subprocess.Popen, grace: float = 15) -> None:
    """Stop a supervised process by closing its stdin, then wait for it."""
    try:
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        # The supervisor itself is wedged. Signalling sudo is the last resort;
        # it relays SIGTERM to the command when it can.
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


_probe_cache: dict[str, tuple[float, bool]] = {}


def can_act_as(account: HostAccount) -> bool:
    """Whether gatekeep is allowed to run commands as this account at all."""
    if is_self(account):
        return True
    cached = _probe_cache.get(account.name)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    try:
        ok = subprocess.run(
            [config.SUDO_BIN, "-n", "-u", account.name, "--", "/usr/bin/true"],
            capture_output=True, timeout=15, cwd="/", check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        ok = False
    _probe_cache[account.name] = (time.monotonic(), ok)
    return ok


def not_permitted(account: HostAccount) -> str:
    return (f"gatekeep runs as {process_account().name} and is not allowed to act as "
            f"{account.name}. An admin on this server needs to add {account.name} "
            f"to the group named in deploy/sudoers.gatekeep.")


# --------------------------------------------------------------------------- #
# passwords
# --------------------------------------------------------------------------- #

def pam_check(account: HostAccount, password: str) -> bool:
    """PAM, as the account itself.

    Running as the account is what lets an unprivileged gatekeep check a password
    at all. It is a separate function so the test suite can replace it: tests
    must never put a password to the real PAM stack.
    """
    try:
        proc = run_op(account, "pam", config.PAM_SERVICE, account.name,
                      input=password.encode("utf-8"), timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[gatekeep] could not check {account.name}'s password: {exc}")
        return False
    if proc.returncode not in (0, EXIT_BAD_PASSWORD):
        # Not a wrong password: the check itself did not run. The form has to
        # say "invalid" either way, so this log is the only place the reason
        # goes. stdin is never echoed, so the password is not in it.
        err = proc.stderr.decode("utf-8", "replace").strip()[-800:]
        print(f"[gatekeep] password check for {account.name} failed to run "
              f"(exit {proc.returncode}){': ' + err if err else ''}")
    return proc.returncode == 0


_lock = threading.Lock()
_failures: dict[str, deque[float]] = {}
_accepted: dict[str, float] = {}
_salt = secrets.token_bytes(16)


def throttled(name: str) -> bool:
    with _lock:
        recent = _failures.get(name)
        if not recent:
            return False
        cutoff = time.monotonic() - config.LOGIN_WINDOW_SECONDS
        while recent and recent[0] < cutoff:
            recent.popleft()
        return len(recent) >= config.LOGIN_MAX_FAILURES


def verify(account: HostAccount, password: str) -> bool:
    """Check a password, with the bookkeeping PAM does not do for us.

    Failures are counted per name, because these are the server's passwords
    now and the login form is a place to guess them. A success is remembered
    briefly, keyed by a salted hash, so a `git fetch` — which authenticates
    every request it makes — does not start a PAM conversation per request.
    """
    key = hashlib.sha256(_salt + account.name.encode() + b"\0"
                         + password.encode("utf-8")).hexdigest()
    with _lock:
        if _accepted.get(key, 0) > time.monotonic():
            return True
    ok = pam_check(account, password)
    with _lock:
        if ok:
            _accepted[key] = time.monotonic() + 300
            _failures.pop(account.name, None)
        else:
            _failures.setdefault(account.name, deque()).append(time.monotonic())
    return ok


def record_failure(name: str) -> None:
    with _lock:
        _failures.setdefault(name, deque()).append(time.monotonic())


def forget(name: str | None = None) -> None:
    """Drop remembered successes and failures, for one name or for everyone."""
    with _lock:
        if name is None:
            _failures.clear()
            _accepted.clear()
            _probe_cache.clear()
        else:
            _failures.pop(name, None)
