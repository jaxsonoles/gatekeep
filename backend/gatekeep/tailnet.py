"""The one place gatekeep talks to `tailscale`.

A deployment is put on the tailnet with `tailscale serve`, one HTTPS port per
repository on this node's own name. Everything here takes integers and returns
what the CLI said; nothing repo-derived reaches an argument (rule 13). The
binary is `config.TAILSCALE_BIN` so the suite can point it at a stub and never
at the real daemon.

Changing the serve config needs the daemon's operator (or root). gatekeep is
neither by default, so `preflight()` turns that refusal into the one sentence
the UI shows, with the command that fixes it.
"""
from __future__ import annotations

import getpass
import json
import re
import socket
import subprocess
import time

from . import config


class TailnetError(RuntimeError):
    """What the CLI refused, in a sentence a person can act on."""


_REFUSED = re.compile(r"access denied|permission denied|operator|not permitted", re.I)
_CACHE_SECONDS = 60
_status_cache: tuple[float, dict] | None = None
_preflight_cache: tuple[float, str | None] | None = None


def operator_hint() -> str:
    return (f"Tailscale operator not set: run "
            f"`sudo tailscale set --operator={getpass.getuser()}` on {socket.gethostname()}")


def _run(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run([config.TAILSCALE_BIN, *args], capture_output=True,
                              text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise TailnetError(f"tailscale is not installed ({config.TAILSCALE_BIN})") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise TailnetError(f"could not run tailscale: {exc}") from exc
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if _REFUSED.search(err):
            raise TailnetError(operator_hint())
        raise TailnetError(f"tailscale {' '.join(args[:2])} failed: {err[:300]}")
    return proc


def _status() -> dict:
    """`tailscale status --json`, cached briefly: the node's name and addresses
    do not change between two ticks of the deployer."""
    global _status_cache
    if _status_cache and time.monotonic() - _status_cache[0] < _CACHE_SECONDS:
        return _status_cache[1]
    proc = _run("status", "--json")
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        raise TailnetError("tailscale status returned something that is not JSON") from exc
    if data.get("BackendState") != "Running":
        raise TailnetError(
            f"tailscale is not running (state {data.get('BackendState') or 'unknown'})")
    _status_cache = (time.monotonic(), data)
    return data


def dns_name() -> str:
    """This node's MagicDNS name, without the trailing dot."""
    name = (_status().get("Self") or {}).get("DNSName") or ""
    name = name.rstrip(".")
    if not name:
        raise TailnetError("this node has no MagicDNS name; enable MagicDNS for the tailnet")
    return name


def self_ips() -> list[str]:
    """The node's tailnet addresses. What the wide-bind check probes."""
    return list((_status().get("Self") or {}).get("TailscaleIPs") or [])


def serve_targets() -> dict[int, str]:
    """`{https_port: proxy_target}` for every `/` handler currently served."""
    proc = _run("serve", "status", "--json")
    out = proc.stdout.strip()
    if not out:
        return {}
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise TailnetError("tailscale serve status returned something that is not JSON") from exc
    targets: dict[int, str] = {}
    for hostport, web in (data.get("Web") or {}).items():
        _, _, port = hostport.rpartition(":")
        root = ((web or {}).get("Handlers") or {}).get("/") or {}
        if port.isdigit() and root.get("Proxy"):
            targets[int(port)] = root["Proxy"]
    return targets


def serve_set(tsport: int, port: int) -> None:
    """Point HTTPS `tsport` at loopback `port`. Setting the same HTTPS port
    again replaces its `/` handler, which is how a redeploy moves the address
    to the new copy without a second entry ever existing."""
    _run("serve", "--bg", f"--https={int(tsport)}", f"http://127.0.0.1:{int(port)}")


def serve_clear(tsport: int) -> None:
    """Remove the HTTPS listener. Idempotent: a port that is not served is
    already the state asked for."""
    try:
        _run("serve", f"--https={int(tsport)}", "off")
    except TailnetError as exc:
        if "operator" in str(exc).lower() or "not installed" in str(exc):
            raise
        # "no serve config" and friends: nothing to remove.


def preflight(fresh: bool = False) -> str | None:
    """None when a deployment could be put on the tailnet right now, else the
    sentence to show. A refusal on the read is mapped to the same operator
    hint as a refusal on a write, so the page is right either way."""
    global _preflight_cache
    if (not fresh and _preflight_cache
            and time.monotonic() - _preflight_cache[0] < _CACHE_SECONDS):
        return _preflight_cache[1]
    try:
        dns_name()
        serve_targets()
        problem = None
    except TailnetError as exc:
        problem = str(exc)
    _preflight_cache = (time.monotonic(), problem)
    return problem


def forget() -> None:
    """Drop the caches. Tests swap the binary; the deployer calls it after a
    refusal so the next tick asks again."""
    global _status_cache, _preflight_cache
    _status_cache = None
    _preflight_cache = None
