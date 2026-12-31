"""Connectors: a person's credential for something outside gatekeep, and the
narrow reads gatekeep will make with it on their behalf.

A connector is one row per account (`connectors`): a kind, a name, a
configuration that holds no secret, and a sealed secret (`vault`). Three
kinds so far. **mail** reads a mailbox over IMAP (`connectors_mail`), with
an app password or a Microsoft sign-in (`msoauth`). **http** fetches a URL
the owner saved, with an optional header for a token. **repo** reads one of
the owner's own repositories: commits, issues, pulls, a file.

Two things about the shape are the whole point (rule 34):

* **A run never holds the secret.** `secret_of` is the one reader, and the
  only thing that calls it is gatekeep itself, in `call`, at the moment it
  makes the request. What comes back is data, capped at `OUTPUT_MAX`.
* **Every route is a person's.** Creating, reading, editing, testing and
  deleting one is `require_human`; there is no scope for it, and a stranger's
  connector is a 404.

Nothing in this module runs on its own. An automation's step names a
connector and a tool, and that is the only caller `call` will ever have.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config, connectors_mail, gitcmd, msoauth, vault
from .auth import Actor, audit
from .db import now

KINDS = ("mail", "http", "repo")
# What the page calls each kind; the Guide names them by these.
KIND_LABELS = {"mail": "Mail", "http": "HTTP", "repo": "Repository"}
MAIL_AUTH = ("password", "xoauth2")
MAX_CONNECTORS = 32
NAME_MAX = 80
SECRET_MAX = 4000
OUTPUT_MAX = 60_000
HTTP_TIMEOUT = 30
# A few sizes past OUTPUT_MAX, so a body is cut by the cap rather than a socket.
HTTP_READ_MAX = OUTPUT_MAX * 4

# What a connector can be asked, by kind. The schema is what the relay will
# advertise to a run; the description is for the person picking a step.
TOOLS: dict[str, dict[str, dict[str, Any]]] = {
    "mail": {
        "search": {
            "description": "Newest messages matching an IMAP search such as "
                           "'UNSEEN', 'FROM \"x\" SINCE 3-Sep-2026'. Headers and a snippet each.",
            "inputSchema": {"type": "object", "properties": {
                "query": {"type": "string", "default": "UNSEEN"},
                "limit": {"type": "integer", "default": 15, "maximum": connectors_mail.MAX_LIMIT}}},
        },
        "read": {
            "description": "One message in full, by the uid search returned.",
            "inputSchema": {"type": "object", "properties": {"uid": {"type": "string"}},
                            "required": ["uid"]},
        },
    },
    "http": {
        "get": {
            "description": "GET the saved URL, with an optional path or query appended.",
            "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    },
    "repo": {
        "commits": {
            "description": "The newest commits on the default branch.",
            "inputSchema": {"type": "object", "properties": {
                "limit": {"type": "integer", "default": 20, "maximum": 100}}},
        },
        "issues": {
            "description": "Issues, open by default.",
            "inputSchema": {"type": "object", "properties": {
                "state": {"type": "string", "enum": ["open", "closed", "all"], "default": "open"}}},
        },
        "pulls": {
            "description": "Pull requests, open by default.",
            "inputSchema": {"type": "object", "properties": {
                "state": {"type": "string", "enum": ["open", "closed", "merged", "all"],
                          "default": "open"}}},
        },
        "file": {
            "description": "One file's text at a ref (default branch unless given).",
            "inputSchema": {"type": "object", "properties": {
                "path": {"type": "string"}, "ref": {"type": "string"}}, "required": ["path"]},
        },
    },
}


class ConnectorError(Exception):
    """The call could not be made, or the connector is misconfigured; the
    message is for the person."""


# --------------------------------------------------------------------------- #
# what a URL may point at
# --------------------------------------------------------------------------- #

def _resolve(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, None)]
    except (OSError, ValueError):
        return []


def host_problem(host: str) -> str:
    """Why gatekeep will not fetch from `host`, or ''. Loopback and private
    ranges are refused because gatekeep itself, and whatever else runs on this
    machine or its network, answers there without asking who is calling."""
    h = (host or "").strip().strip("[]").lower()
    if not h:
        return "the URL names no host"
    if h == "localhost" or h.endswith(".localhost") or h.endswith(".local"):
        return f"{h} is this machine"
    try:
        addrs: list[Any] = [ipaddress.ip_address(h)]
    except ValueError:
        addrs = _resolve(h)
        if not addrs:
            return f"{h} does not resolve"
    for addr in addrs:
        if (addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_reserved
                or addr.is_multicast or addr.is_unspecified):
            return f"{h} is a private or local address"
    return ""


def url_problem(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "not a URL"
    if parts.scheme not in ("http", "https"):
        return "the URL must start with http:// or https://"
    if "@" in parts.netloc:
        return "a URL with a login in it is refused; put the token in the header instead"
    return host_problem(parts.hostname or "")


class _RedirectGuard(urllib.request.HTTPRedirectHandler):
    """A public URL that redirects to a private one is the same fetch by
    another route, so every hop is checked like the first."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        problem = url_problem(newurl)
        if problem:
            raise ConnectorError(f"the redirect was refused: {problem}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_get(url: str, headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET", headers={
        "User-Agent": "gatekeep-connector", "Accept": "*/*", **headers})
    opener = urllib.request.build_opener(_RedirectGuard)
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT) as res:
            raw = res.read(HTTP_READ_MAX + 1)
            status, ctype = res.status, res.headers.get("content-type", "")
    except urllib.error.HTTPError as exc:
        raw = exc.read(HTTP_READ_MAX + 1)
        status, ctype = exc.code, exc.headers.get("content-type", "")
    except ConnectorError:
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ConnectorError(f"could not fetch: {exc}") from exc
    return {"status": status, "content_type": ctype,
            "body": raw[:HTTP_READ_MAX].decode("utf-8", "replace"),
            "truncated": len(raw) > HTTP_READ_MAX}


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #

def _clean_str(config_: dict[str, Any], key: str, limit: int = 300) -> str:
    value = config_.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{key} is too long")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{key} cannot span lines")
    return value


def validate_config(conn: sqlite3.Connection, actor: Actor, kind: str,
                    config_: dict[str, Any]) -> dict[str, Any]:
    """The configuration as gatekeep will keep it: only the keys the kind
    uses, each checked. Raises ValueError with the sentence to show."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(config_, dict):
        raise ValueError("config must be an object")
    if kind == "mail":
        host = _clean_str(config_, "host")
        address = _clean_str(config_, "address")
        auth = _clean_str(config_, "auth") or "password"
        folder = _clean_str(config_, "folder") or "INBOX"
        client_id = _clean_str(config_, "client_id")
        tls = config_.get("tls", True)
        port = config_.get("port")
        if not host:
            raise ValueError("mail needs the IMAP host, like imap.gmail.com")
        if not address or "@" not in address:
            raise ValueError("mail needs the mailbox address")
        if auth not in MAIL_AUTH:
            raise ValueError("auth is password (an app password) or xoauth2 (a Microsoft sign-in)")
        if auth == "xoauth2" and not client_id:
            raise ValueError("a Microsoft sign-in needs the Azure app's client id")
        if not isinstance(tls, bool):
            raise ValueError("tls is true or false")
        if port is not None:
            if not isinstance(port, int) or not 1 <= port <= 65535:
                raise ValueError("port is a number")
        if not tls:
            # A password in the clear stays on this machine or nowhere.
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    raise ValueError
            except ValueError:
                raise ValueError("IMAP without TLS is allowed only to this machine") from None
        out: dict[str, Any] = {"host": host, "address": address, "auth": auth,
                               "folder": folder, "tls": tls}
        if port is not None:
            out["port"] = port
        if client_id:
            out["client_id"] = client_id
        return out
    if kind == "http":
        url = _clean_str(config_, "url", 2000)
        header_name = _clean_str(config_, "header_name", 80)
        problem = url_problem(url) if url else "http needs a URL"
        if problem:
            raise ValueError(problem)
        if header_name and not header_name.replace("-", "").isalnum():
            raise ValueError("a header name is letters, digits and dashes")
        out = {"url": url}
        if header_name:
            out["header_name"] = header_name
        return out
    repo_id = config_.get("repo_id")
    if not isinstance(repo_id, int):
        raise ValueError("repo needs a repository")
    if conn.execute("SELECT 1 FROM repos WHERE id=? AND owner_id=?",
                    (repo_id, actor.user_id)).fetchone() is None:
        raise ValueError("no such repository")
    return {"repo_id": repo_id}


def secret_fields(kind: str, config_: dict[str, Any]) -> list[str]:
    """Which secret the page asks for, given the configuration. Empty means
    none is needed, or it arrives another way (a sign-in)."""
    if kind == "mail":
        return ["password"] if config_.get("auth", "password") == "password" else []
    if kind == "http":
        return ["header_value"] if config_.get("header_name") else []
    return []


def _destination(kind: str, config_: dict[str, Any]) -> tuple[Any, ...]:
    """Where a secret is sent. One is only ever good for the place it was
    given for: nobody can read it back, so nobody may redirect it either."""
    if kind == "mail":
        return (config_.get("host"), config_.get("port"), config_.get("tls", True))
    if kind == "http":
        return tuple(urllib.parse.urlsplit(config_.get("url") or "")[:2])
    return ()


def validate_secret(kind: str, config_: dict[str, Any],
                    secret: dict[str, Any] | None) -> dict[str, str]:
    """The secret as it will be sealed: only the field the kind wants, and
    that one present when the configuration calls for it."""
    wanted = secret_fields(kind, config_)
    if kind == "mail" and config_.get("auth") == "xoauth2":
        wanted = ["refresh_token"]        # arrives from the sign-in; a paste is accepted too
    secret = secret or {}
    if not isinstance(secret, dict):
        raise ValueError("secret must be an object")
    for key, value in secret.items():
        if key not in wanted:
            raise ValueError(f"{key} is not a secret this connector takes")
        if not isinstance(value, str) or len(value) > SECRET_MAX:
            raise ValueError(f"{key} must be text")
    return {k: v for k, v in secret.items() if v}


def _needs_secret(kind: str, config_: dict[str, Any]) -> bool:
    return bool(secret_fields(kind, config_))


# --------------------------------------------------------------------------- #
# rows
# --------------------------------------------------------------------------- #

def _load(conn: sqlite3.Connection, connector_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM connectors WHERE id=?", (connector_id,)).fetchone()


def get(conn: sqlite3.Connection, user_id: int, connector_id: int) -> sqlite3.Row | None:
    """The row, if it is this account's. Anything else is None, which the
    router turns into a 404: a connector nobody else can see is one nobody
    else can guess at (rule 4)."""
    return conn.execute("SELECT * FROM connectors WHERE id=? AND owner_id=?",
                        (connector_id, user_id)).fetchone()


def list_for(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM connectors WHERE owner_id=? ORDER BY name, id",
                        (user_id,)).fetchall()


def config_of(row: sqlite3.Row) -> dict[str, Any]:
    try:
        got = json.loads(row["config"] or "{}")
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def secret_of(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, str]:
    """The secret in the clear. The only reader of the column in gatekeep,
    called by `call` and `probe` and by nothing that answers a request."""
    if not row["secret"]:
        return {}
    try:
        got = json.loads(vault.open_sealed(row["secret"]))
    except (vault.SecretError, ValueError) as exc:
        raise ConnectorError(f"the saved secret cannot be read: {exc}") from exc
    return got if isinstance(got, dict) else {}


def _store_secret(conn: sqlite3.Connection, connector_id: int,
                  secret: dict[str, str] | None) -> None:
    blob = vault.seal(json.dumps(secret)) if secret else None
    conn.execute("UPDATE connectors SET secret=?, updated_at=? WHERE id=?",
                 (blob, now(), connector_id))


def create(conn: sqlite3.Connection, actor: Actor, kind: str, name: str,
           config_: dict[str, Any], secret: dict[str, Any] | None) -> sqlite3.Row:
    name = (name or "").strip()
    if not name or len(name) > NAME_MAX:
        raise ValueError("a connector needs a name")
    if len(list_for(conn, actor.user_id)) >= MAX_CONNECTORS:
        raise ValueError(f"an account keeps at most {MAX_CONNECTORS} connectors")
    cfg = validate_config(conn, actor, kind, config_)
    sealed = validate_secret(kind, cfg, secret)
    if _needs_secret(kind, cfg) and not sealed:
        raise ValueError(f"this connector needs its {secret_fields(kind, cfg)[0]}")
    ts = now()
    cur = conn.execute(
        """INSERT INTO connectors (owner_id, kind, name, config, secret, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?)""",
        (actor.user_id, kind, name, json.dumps(cfg),
         vault.seal(json.dumps(sealed)) if sealed else None, ts, ts))
    audit(conn, actor, "connector.create", None, f"{name} ({kind})")
    return _load(conn, int(cur.lastrowid))


def update(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row, *,
           name: str | None = None, config_: dict[str, Any] | None = None,
           secret: dict[str, Any] | None = None) -> sqlite3.Row:
    """Edit what was given. A secret left out is kept, unless the edit sends
    it somewhere else; one given replaces the whole secret, so a page never
    has to read the old one back."""
    kind = row["kind"]
    new_name = row["name"] if name is None else (name or "").strip()
    if not new_name or len(new_name) > NAME_MAX:
        raise ValueError("a connector needs a name")
    cfg = validate_config(conn, actor, kind, config_) if config_ is not None else config_of(row)
    conn.execute("UPDATE connectors SET name=?, config=?, updated_at=?, last_error='' WHERE id=?",
                 (new_name, json.dumps(cfg), now(), row["id"]))
    dropped = False
    if secret is not None:
        sealed = validate_secret(kind, cfg, secret)
        _store_secret(conn, row["id"], sealed)
    elif config_ is not None and (
            secret_fields(kind, cfg) != secret_fields(kind, config_of(row))
            or _destination(kind, cfg) != _destination(kind, config_of(row))):
        # The configuration now wants a different secret than the one kept, or
        # sends it somewhere else; keeping the old one would hand the wrong
        # credential to the wrong host.
        _store_secret(conn, row["id"], None)
        wanted = secret_fields(kind, cfg) or cfg.get("auth") == "xoauth2"
        dropped = bool(row["secret"] and wanted)
    if dropped:
        # Said on the row, where the last good test would otherwise still show.
        conn.execute("UPDATE connectors SET tested_at=NULL, last_error=? WHERE id=?",
                     ("this edit changed where the secret goes, so the saved one was removed; "
                      + ("sign in again" if cfg.get("auth") == "xoauth2"
                         else "edit the connector and set it again"), row["id"]))
    audit(conn, actor, "connector.edit", None, f"{new_name} ({kind})"
          + (", secret replaced" if secret else ", secret removed" if dropped else ""))
    return _load(conn, row["id"])


def delete(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row) -> None:
    conn.execute("DELETE FROM connectors WHERE id=?", (row["id"],))
    audit(conn, actor, "connector.delete", None, f"{row['name']} ({row['kind']})")


def connector_json(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """What a page sees. The secret column is not here, and neither is any
    value derived from it: `has_secret` is the whole answer."""
    cfg = config_of(row)
    if row["kind"] == "repo":
        # The page shows a name; the id is what the row keeps, because a
        # rename must not detach the connector.
        repo = conn.execute("SELECT owner_id, name FROM repos r WHERE id=?",
                            (cfg.get("repo_id"),)).fetchone()
        owner = conn.execute("SELECT username FROM users WHERE id=?",
                             (repo["owner_id"],)).fetchone() if repo else None
        cfg = {**cfg, "repo_name": f"{owner['username']}/{repo['name']}"
               if repo and owner else "(deleted)"}
    pending = conn.execute("SELECT expires_at FROM connector_oauth WHERE connector_id=?",
                           (row["id"],)).fetchone()
    return {
        "id": row["id"], "kind": row["kind"], "name": row["name"], "config": cfg,
        "has_secret": bool(row["secret"]),
        "secret_fields": secret_fields(row["kind"], cfg),
        "tools": [t["tool"] for t in tool_list(row)],
        "last_error": row["last_error"] or "",
        "tested_at": row["tested_at"],
        "oauth_pending": bool(pending and pending["expires_at"] > now()),
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #

def tool_name(row: sqlite3.Row, tool: str) -> str:
    """One name per (connector, tool), the way a run will see it."""
    return f"{row['kind']}{row['id']}_{tool}"


def tool_list(row: sqlite3.Row) -> list[dict[str, Any]]:
    return [{"name": tool_name(row, tool), "connector_id": row["id"], "tool": tool,
             "description": f"{row['name']}: {spec['description']}",
             "inputSchema": spec["inputSchema"]}
            for tool, spec in TOOLS.get(row["kind"], {}).items()]


def _cap(text: str) -> str:
    if len(text) <= OUTPUT_MAX:
        return text
    return text[:OUTPUT_MAX] + "\n…(truncated by gatekeep)"


def _mail_secret(conn: sqlite3.Connection, row: sqlite3.Row, cfg: dict[str, Any],
                 secret: dict[str, str]) -> dict[str, str]:
    """What the IMAP login needs now. A Microsoft sign-in is refreshed here,
    and the rotated refresh token is sealed back before the token is used."""
    if cfg.get("auth") != "xoauth2":
        if not secret.get("password"):
            raise ConnectorError("no password saved; edit the connector and set one")
        return secret
    token = secret.get("refresh_token")
    if not token:
        raise ConnectorError("not signed in to Microsoft yet")
    try:
        access, rotated = msoauth.refresh(str(cfg.get("client_id")), token)
    except msoauth.OAuthError as exc:
        raise ConnectorError(str(exc)) from exc
    if rotated and rotated != token:
        _store_secret(conn, row["id"], {"refresh_token": rotated})
    return {"access_token": access}


def _repo_of(conn: sqlite3.Connection, row: sqlite3.Row, cfg: dict[str, Any]) -> sqlite3.Row:
    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN users u ON u.id = r.owner_id WHERE r.id=? AND r.owner_id=?""",
        (cfg.get("repo_id"), row["owner_id"])).fetchone()
    if repo is None:
        raise ConnectorError("the repository this connector names is gone")
    return repo


def _repo_call(conn: sqlite3.Connection, row: sqlite3.Row, cfg: dict[str, Any],
               tool: str, args: dict[str, Any]) -> Any:
    repo = _repo_of(conn, row, cfg)
    if tool in ("issues", "pulls"):
        state = str(args.get("state") or "open")
        table = "issues" if tool == "issues" else "pulls"
        extra = ", head_branch, base_branch, merged_at" if tool == "pulls" else ""
        where = "" if state == "all" else " AND state=?"
        params: tuple[Any, ...] = (repo["id"],) + (() if state == "all" else (state,))
        rows = conn.execute(
            f"""SELECT number, title, state, author_name, created_at, updated_at,
                       substr(body, 1, 1000) AS body{extra}
                FROM {table} WHERE repo_id=?{where} ORDER BY number DESC LIMIT 100""",
            params).fetchall()
        return [dict(r) for r in rows]
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    if not git_dir.exists():
        raise ConnectorError("the repository is not on disk")
    try:
        if tool == "commits":
            limit = max(1, min(int(args.get("limit") or 20), 100))
            return [{"sha": c["short_sha"], "author": c["author"]["name"],
                     "date": c["authored_at"], "subject": c["subject"]}
                    for c in gitcmd.log(git_dir, repo["default_branch"], limit=limit)]
        if tool == "file":
            path = str(args.get("path") or "").strip().lstrip("/")
            if not path or ".." in path.split("/") or "\n" in path:
                raise ConnectorError("path is a file inside the repository")
            ref = str(args.get("ref") or repo["default_branch"]).strip()
            if ref.startswith("-"):
                raise ConnectorError("ref is a branch, tag or commit")
            blob = gitcmd.read_blob(git_dir, ref, path)
            if blob["binary"] or blob["content"] is None:
                raise ConnectorError(f"{path} is not a text file")
            return {"path": path, "ref": ref, "content": blob["content"][:OUTPUT_MAX]}
    except (gitcmd.GitError, ValueError) as exc:
        raise ConnectorError(f"git could not answer: {str(exc)[:300]}") from exc
    raise ConnectorError(f"unknown tool {tool}")


def call(conn: sqlite3.Connection, row: sqlite3.Row, tool: str,
         args: dict[str, Any] | None = None) -> str:
    """Make one read with the connector's credential. Returns JSON text,
    capped. Raises ConnectorError with a sentence for the person."""
    args = args if isinstance(args, dict) else {}
    if tool not in TOOLS.get(row["kind"], {}):
        raise ConnectorError(f"{row['name']} has no tool called {tool}")
    cfg = config_of(row)
    kind = row["kind"]
    try:
        if kind == "mail":
            secret = _mail_secret(conn, row, cfg, secret_of(conn, row))
            if tool == "search":
                result = connectors_mail.search(cfg, secret, str(args.get("query") or "UNSEEN"),
                                                int(args.get("limit") or 15))
            else:
                result = connectors_mail.read(cfg, secret, str(args.get("uid") or ""))
        elif kind == "http":
            path = str(args.get("path") or "")
            if path and (not path.startswith(("/", "?")) or "://" in path
                         or any(c in path for c in " \r\n\t")):
                raise ConnectorError("path starts with / or ? and names no host")
            headers = {}
            if cfg.get("header_name"):
                value = secret_of(conn, row).get("header_value")
                if not value:
                    raise ConnectorError("no header value saved; edit the connector and set one")
                headers[cfg["header_name"]] = value
            url = cfg["url"].rstrip("/") + path if path.startswith("/") else cfg["url"] + path
            result = _http_get(url, headers)
        else:
            result = _repo_call(conn, row, cfg, tool, args)
    except (connectors_mail.MailError, ValueError) as exc:
        raise ConnectorError(str(exc)) from exc
    return _cap(json.dumps(result, ensure_ascii=False, indent=1))


def probe(conn: sqlite3.Connection, row: sqlite3.Row) -> str:
    """What Test does: the smallest real call, and one sentence back."""
    cfg = config_of(row)
    kind = row["kind"]
    try:
        if kind == "mail":
            return connectors_mail.probe(cfg, _mail_secret(conn, row, cfg, secret_of(conn, row)))
        if kind == "http":
            got = json.loads(call(conn, row, "get", {}))
            return f"HTTP {got['status']}, {got.get('content_type') or 'no content type'}"
        repo = _repo_of(conn, row, cfg)
        git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
        count = gitcmd.commit_count(git_dir, repo["default_branch"]) \
            if git_dir.exists() and not gitcmd.is_empty(git_dir) else 0
        return f"{repo['owner_name']}/{repo['name']}: {count} commits on {repo['default_branch']}"
    except (connectors_mail.MailError, gitcmd.GitError, ValueError) as exc:
        raise ConnectorError(str(exc)) from exc


def record_test(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row) -> tuple[bool, str]:
    """Run `probe` and keep the verdict on the row, so the page shows the
    last thing that happened without another call."""
    try:
        detail = probe(conn, row)
        ok = True
    except ConnectorError as exc:
        detail, ok = str(exc), False
    conn.execute("UPDATE connectors SET tested_at=?, last_error=? WHERE id=?",
                 (now(), "" if ok else detail, row["id"]))
    audit(conn, actor, "connector.test", None,
          f"{row['name']} ({row['kind']}): {'ok' if ok else 'failed'}")
    return ok, detail


# --------------------------------------------------------------------------- #
# the Microsoft sign-in
# --------------------------------------------------------------------------- #

def oauth_start(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row) -> dict[str, Any]:
    cfg = config_of(row)
    if row["kind"] != "mail" or cfg.get("auth") != "xoauth2":
        raise ValueError("only a mail connector with a Microsoft sign-in has one to start")
    try:
        flow = msoauth.device_start(str(cfg.get("client_id")))
    except msoauth.OAuthError as exc:
        raise ValueError(str(exc)) from exc
    expires = int(flow.get("expires_in") or 900)
    ts = now()
    conn.execute(
        """INSERT INTO connector_oauth (connector_id, device_code, interval_s, expires_at, created_at)
           VALUES (?,?,?,?,?)
           ON CONFLICT(connector_id) DO UPDATE SET device_code=excluded.device_code,
               interval_s=excluded.interval_s, expires_at=excluded.expires_at,
               polled_at=NULL, created_at=excluded.created_at""",
        (row["id"], vault.seal(str(flow["device_code"])), int(flow.get("interval") or 5),
         _after(expires), ts))
    audit(conn, actor, "connector.oauth", None, f"{row['name']}: sign-in started")
    return {"user_code": flow["user_code"], "verification_uri": flow.get("verification_uri", ""),
            "expires_in": expires, "message": flow.get("message", "")}


def oauth_poll(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row) -> dict[str, Any]:
    """One look. `pending` until the person has signed in, `done` once the
    refresh token is sealed, `error` when the flow is over without one."""
    pending = conn.execute("SELECT * FROM connector_oauth WHERE connector_id=?",
                           (row["id"],)).fetchone()
    if pending is None:
        return {"status": "error", "detail": "no sign-in is in progress; start one"}
    ts = now()
    if pending["expires_at"] <= ts:
        conn.execute("DELETE FROM connector_oauth WHERE connector_id=?", (row["id"],))
        return {"status": "error", "detail": "the sign-in code expired before it was used; start again"}
    if pending["polled_at"] and pending["polled_at"] > _after(-int(pending["interval_s"])):
        return {"status": "pending", "detail": "waiting for the sign-in"}
    conn.execute("UPDATE connector_oauth SET polled_at=? WHERE connector_id=?", (ts, row["id"]))
    cfg = config_of(row)
    try:
        token = msoauth.device_poll(str(cfg.get("client_id")),
                                    vault.open_sealed(pending["device_code"]))
    except (msoauth.OAuthError, vault.SecretError) as exc:
        conn.execute("DELETE FROM connector_oauth WHERE connector_id=?", (row["id"],))
        audit(conn, actor, "connector.oauth", None, f"{row['name']}: sign-in failed")
        return {"status": "error", "detail": str(exc)}
    if token is None:
        return {"status": "pending", "detail": "waiting for the sign-in"}
    refresh = str(token.get("refresh_token") or "")
    if not refresh:
        conn.execute("DELETE FROM connector_oauth WHERE connector_id=?", (row["id"],))
        return {"status": "error",
                "detail": "Microsoft signed you in but gave no refresh token; "
                          "the app registration needs offline_access"}
    _store_secret(conn, row["id"], {"refresh_token": refresh})
    conn.execute("""UPDATE connectors SET last_error='', tested_at=? WHERE id=?""",
                 (ts, row["id"]))
    conn.execute("DELETE FROM connector_oauth WHERE connector_id=?", (row["id"],))
    audit(conn, actor, "connector.oauth", None, f"{row['name']}: signed in")
    return {"status": "done", "detail": "signed in"}


def _after(seconds: int) -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))
