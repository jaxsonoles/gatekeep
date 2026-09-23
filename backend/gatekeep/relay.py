"""The permission relay: the small MCP server Claude Code asks when a tool
needs permission, which asks a person through gatekeep.

Under `acceptEdits` in print mode a tool the mode does not cover — a shell
command, mostly — used to be denied on the spot, because nobody was there to
answer. This is the somebody. The CLI is started with
`--permission-prompt-tool mcp__gatekeep__approve` and an `--mcp-config` naming
this file as the one server, so every prompt reaches `approve` here, which
posts it to gatekeep over loopback and waits for the owner's answer.

Two things about its shape are deliberate:

* **It runs as the account the run runs as.** It is spawned by the CLI, so it
  is shipped the way `hostside.py` is — as source on the command line — and
  uses nothing but the standard library, because it must run under a plain
  `/usr/bin/python3` in an account that cannot read gatekeep's virtualenv.
* **The token it carries grants nothing.** It lets this run post a question
  and read the answer, and it dies with the run. The answer itself comes only
  from a signed-in person; a run that read its own token could at most ask.

Nothing here decides anything. No answer within the wait is a deny, exactly
what the run would have got before this existed, only later.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

SERVER_NAME = "gatekeep"
TOOL_NAME = "approve"
# What the CLI is told to call: mcp__<server>__<tool>.
PROMPT_TOOL = f"mcp__{SERVER_NAME}__{TOOL_NAME}"

TOOL_SCHEMA = {
    "name": TOOL_NAME,
    "description": "Ask the run's owner whether this tool call may go ahead.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string"},
            "input": {"type": "object"},
            "tool_use_id": {"type": "string"},
        },
        "required": ["tool_name", "input"],
    },
}

# The second tool, offered only to a run gatekeep booted an app for: an
# endpoints run. It reaches exactly one address, the run's own loopback port,
# which is why the tool takes a path and never a URL. Nothing it can do
# outlives the run: the app has no secrets and a scratch data directory.
FETCH_TOOL_NAME = "fetch"
FETCH_TOOL = f"mcp__{SERVER_NAME}__{FETCH_TOOL_NAME}"
FETCH_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
FETCH_BODY_MAX = 8000
FETCH_TIMEOUT = 20

FETCH_SCHEMA = {
    "name": FETCH_TOOL_NAME,
    "description": ("Send one HTTP request to the app gatekeep started for this "
                    "run and return its status, headers and the start of its body. "
                    "Takes a path such as /api/items, never a host."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "method": {"type": "string", "enum": list(FETCH_METHODS)},
            "path": {"type": "string"},
            "body": {"type": "string"},
            "content_type": {"type": "string"},
        },
        "required": ["method", "path"],
    },
}


def fetch(port: str, method: str, path: str, body: str = "",
          content_type: str = "") -> dict:
    """One request to 127.0.0.1:port. Anything that names a host, a scheme or
    a port is refused before a socket is opened, and so is a method off the
    list: the tool is a probe of one app, not a client."""
    import http.client

    method = (method or "").upper()
    if method not in FETCH_METHODS:
        return {"error": f"method must be one of {', '.join(FETCH_METHODS)}"}
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") \
            or "://" in path or "\n" in path or "\r" in path:
        return {"error": "path must start with / and name no host"}
    try:
        port_no = int(port)
    except (TypeError, ValueError):
        return {"error": "no app is running for this run"}
    headers = {}
    data = None
    if body:
        data = body.encode("utf-8")
        headers["Content-Type"] = content_type or "application/json"
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port_no, timeout=FETCH_TIMEOUT)
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read(FETCH_BODY_MAX + 1)
        out = {
            "status": res.status,
            "headers": {k: v for k, v in res.getheaders()
                        if k.lower() in ("content-type", "content-length", "location",
                                         "set-cookie", "cache-control")},
            "body": raw[:FETCH_BODY_MAX].decode("utf-8", "replace"),
            "truncated": len(raw) > FETCH_BODY_MAX,
        }
        conn.close()
        return out
    except OSError as exc:
        return {"error": f"the app did not answer: {exc}"}


def _http(method: str, url: str, token: str, body: dict | None = None,
          timeout: float = 40) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "X-Gatekeep-Relay": token})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8") or "{}")


def ask(base: str, run_id: str, token: str, tool_name: str, tool_input: dict,
        wait_seconds: float, poll_wait: float = 25) -> dict:
    """Post the question and wait for the answer. Returns the CLI's shape:
    {"behavior": "allow", "updatedInput": ...} or {"behavior": "deny", "message": ...}."""
    root = f"{base.rstrip('/')}/api/relay/{run_id}/prompts"
    try:
        opened = _http("POST", root, token, {"tool_name": tool_name, "input": tool_input})
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"behavior": "deny", "message": f"gatekeep could not be asked: {exc}"}
    pid = opened.get("id")
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        left = max(1, min(poll_wait, deadline - time.time()))
        try:
            got = _http("GET", f"{root}/{pid}?wait={int(left)}", token, timeout=left + 15)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return {"behavior": "deny", "message": f"gatekeep stopped answering: {exc}"}
        if got.get("decision") == "allow":
            return {"behavior": "allow", "updatedInput": tool_input}
        if got.get("decision") == "deny":
            return {"behavior": "deny",
                    "message": got.get("message") or "the owner said no"}
    try:
        _http("POST", f"{root}/{pid}/expire", token, {})
    except (urllib.error.URLError, OSError, ValueError):
        pass
    return {"behavior": "deny",
            "message": f"nobody answered within {int(wait_seconds)} seconds"}


def _reply(msg_id, result) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


def _error(msg_id, code: int, message: str) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id,
                                 "error": {"code": code, "message": message}}) + "\n")
    sys.stdout.flush()


def serve() -> None:
    """MCP over stdio: one JSON-RPC message per line, answers on stdout,
    anything else on stderr."""
    base = os.environ.get("GATEKEEP_RELAY_URL", "")
    run_id = os.environ.get("GATEKEEP_RELAY_RUN", "")
    token = os.environ.get("GATEKEEP_RELAY_TOKEN", "")
    wait = float(os.environ.get("GATEKEEP_RELAY_WAIT", "600"))
    # Set only for a run gatekeep booted an app for; without it the fetch
    # tool is not even listed.
    app_port = os.environ.get("GATEKEEP_RELAY_PORT", "")
    tools = [TOOL_SCHEMA] + ([FETCH_SCHEMA] if app_port else [])
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            _reply(msg_id, {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": SERVER_NAME, "version": "1"}})
        elif method == "tools/list":
            _reply(msg_id, {"tools": tools})
        elif method == "tools/call":
            args = params.get("arguments") or {}
            if params.get("name") == FETCH_TOOL_NAME and app_port:
                got = fetch(app_port, str(args.get("method") or ""),
                            args.get("path"), str(args.get("body") or ""),
                            str(args.get("content_type") or ""))
                _reply(msg_id, {"content": [{"type": "text", "text": json.dumps(got)}],
                                "isError": "error" in got})
                continue
            if params.get("name") != TOOL_NAME:
                _error(msg_id, -32602, "unknown tool")
                continue
            tool_input = args.get("input")
            if not isinstance(tool_input, dict):
                tool_input = {}
            if not (base and run_id and token):
                decision = {"behavior": "deny", "message": "the relay is not configured"}
            else:
                decision = ask(base, run_id, token, str(args.get("tool_name") or "tool"),
                               tool_input, wait)
            _reply(msg_id, {"content": [{"type": "text", "text": json.dumps(decision)}]})
        elif method == "ping":
            _reply(msg_id, {})
        elif msg_id is not None:
            _error(msg_id, -32601, f"unknown method {method}")
        # notifications (no id) are acknowledged by saying nothing


if __name__ == "__main__":
    serve()
