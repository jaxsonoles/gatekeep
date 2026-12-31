"""Git smart-HTTP v1/v2 so `git clone`, `fetch` and `push` talk to gatekeep directly.

    git clone http://127.0.0.1:8787/git/local/myrepo.git

Reads on a public repo are anonymous; writes always need credentials — either
your login, or an agent token in the password field.
"""
from __future__ import annotations

import base64
import gzip
import os
import sqlite3
import subprocess
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .. import checks, config, deploy, gitcmd, hostaccount
from ..access import git_dir, load_repo
from ..auth import (SESSION_COOKIE, Actor, agent_for_token, audit,
                    user_for_session, verify_password)

from ..db import get_db, now

router = APIRouter(prefix="/git", tags=["git"])

SERVICES = {"git-upload-pack": "read", "git-receive-pack": "write"}
UNAUTHORIZED = Response(
    status_code=401,
    content="authentication required\n",
    headers={"WWW-Authenticate": 'Basic realm="gatekeep"'},
)


def _pkt(line: str) -> bytes:
    data = line.encode()
    return f"{len(data) + 4:04x}".encode() + data


def _basic_actor(request: Request, conn: sqlite3.Connection) -> Actor | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        # Fall back to a browser session so the UI can hit these URLs too.
        token = request.cookies.get(SESSION_COOKIE)

        if token:
            user = user_for_session(conn, token)
            if user:
                return Actor("user", user["id"], user["username"], user["id"])
        return None
    try:
        raw = base64.b64decode(header[6:].strip()).decode("utf-8", "replace")
    except Exception:
        return None
    username, _, password = raw.partition(":")
    if password.startswith("gatekeep_"):
        row = agent_for_token(conn, password)
        if row:
            return Actor("agent", row["agent_id"], row["agent_name"], row["owner_id"],
                         tuple(s.strip() for s in row["scopes"].split(",") if s.strip()),
                         row["repo_id"])
        return None
    user = conn.execute("SELECT * FROM users WHERE username = ? AND disabled = 0",
                        (username,)).fetchone()
    if user is None:
        return None
    if config.system_auth():
        # The server account's password, through the same door as the sign-in
        # form — including its failure count, so git is not a way round it.
        account = hostaccount.lookup(user["os_user"] or "")
        if (account is None or hostaccount.throttled(account.name)
                or not hostaccount.can_act_as(account)
                or not hostaccount.verify(account, password)):
            return None
        return Actor("user", user["id"], user["username"], user["id"])
    if hostaccount.throttled(username):
        return None
    if verify_password(password, user["password_hash"]):
        return Actor("user", user["id"], user["username"], user["id"])
    hostaccount.record_failure(username)
    return None


def _authorize(repo: sqlite3.Row, actor: Actor | None, need: str) -> None:
    if need == "read":
        if actor is None and (repo["is_private"] or config.REQUIRE_LOGIN):
            # 401, not 404, so git prompts for credentials; the 404 for a
            # private repo comes once we know who is asking (rule 4).
            raise HTTPException(status_code=401, detail="authentication required")
        if actor is None or (actor.kind == "user" and not repo["is_private"]):
            return                       # internal: any account may clone it
        # Same rule as access.check_read: an agent clones only its owner's.
        if actor.user_id != repo["owner_id"] or not actor.may_touch_repo(repo["id"]):
            raise HTTPException(status_code=404, detail="repository not found")
        if actor.kind == "agent" and not actor.can("repo:read"):
            raise HTTPException(status_code=403, detail="token cannot read this repo")
        return

    # write
    if actor is None:
        raise HTTPException(status_code=401, detail="authentication required")
    if actor.user_id != repo["owner_id"]:
        if repo["is_private"]:           # a 403 would say it exists (rule 4)
            raise HTTPException(status_code=404, detail="repository not found")
        raise HTTPException(status_code=403, detail="not your repository")
    if actor.kind == "agent":
        if not actor.may_touch_repo(repo["id"]):
            raise HTTPException(status_code=403, detail="token is pinned elsewhere")
        if not actor.can("repo:write"):
            raise HTTPException(status_code=403, detail="token cannot push")
        if not repo["agent_write"]:
            raise HTTPException(status_code=403,
                                detail="agent pushes are disabled on this repository")


def _resolve(conn: sqlite3.Connection, owner: str, name: str):
    name = name[:-4] if name.endswith(".git") else name
    repo = load_repo(conn, owner, name)
    gd = git_dir(repo)
    if not gd.exists():
        raise HTTPException(status_code=404, detail="repository not found")
    return repo, gd


def _env(request: Request) -> dict[str, str]:
    env = dict(os.environ)
    proto = request.headers.get("git-protocol")
    if proto:
        env["GIT_PROTOCOL"] = proto
    return env


def _ref_snapshot(gd: Path) -> dict[str, str]:
    out = gitcmd.run(gd, "for-each-ref", "--format=%(refname) %(objectname)")
    snap = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2:
            snap[parts[0]] = parts[1]
    return snap


@router.get("/{owner}/{name}/info/refs")
def info_refs(owner: str, name: str, request: Request, service: str = "",
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    if service not in SERVICES:
        raise HTTPException(status_code=400,
                            detail="only the smart protocol is supported")
    repo, gd = _resolve(conn, owner, name)
    actor = _basic_actor(request, conn)
    try:
        _authorize(repo, actor, SERVICES[service])
    except HTTPException as e:
        if e.status_code == 401:
            return UNAUTHORIZED
        raise

    proc = subprocess.run(
        ["git", service.removeprefix("git-"), "--stateless-rpc",
         "--advertise-refs", str(gd)],
        capture_output=True, env=_env(request), check=False,
    )
    if proc.returncode != 0:
        raise HTTPException(status_code=500,
                            detail=proc.stderr.decode("utf-8", "replace")[:400])
    body = _pkt(f"# service={service}\n") + b"0000" + proc.stdout
    return Response(
        content=body,
        media_type=f"application/x-{service}-advertisement",
        headers={"Cache-Control": "no-cache, max-age=0, must-revalidate",
                 "Pragma": "no-cache"},
    )


async def _rpc(service: str, owner: str, name: str, request: Request,
               conn: sqlite3.Connection) -> Response:
    repo, gd = _resolve(conn, owner, name)
    actor = _basic_actor(request, conn)
    try:
        _authorize(repo, actor, SERVICES[service])
    except HTTPException as e:
        if e.status_code == 401:
            return UNAUTHORIZED
        raise

    body = await request.body()
    if request.headers.get("content-encoding", "").lower() == "gzip":
        body = gzip.decompress(body)

    before = _ref_snapshot(gd) if service == "git-receive-pack" else {}

    proc = subprocess.run(
        ["git", service.removeprefix("git-"), "--stateless-rpc", str(gd)],
        input=body, capture_output=True, env=_env(request), check=False,
    )
    if proc.returncode != 0:
        raise HTTPException(status_code=500,
                            detail=proc.stderr.decode("utf-8", "replace")[:400])

    if service == "git-receive-pack":
        after = _ref_snapshot(gd)
        changed = [r for r in set(before) | set(after)
                   if before.get(r) != after.get(r)]
        if changed:
            conn.execute("UPDATE repos SET updated_at=? WHERE id=?",
                         (now(), repo["id"]))
            audit(conn, actor, "git.push", repo["id"],
                  ", ".join(sorted(r.removeprefix("refs/heads/") for r in changed)))
            deploy.after_push(conn, repo, changed)
            checks.after_push(conn, repo, changed)

    return Response(
        content=proc.stdout,
        media_type=f"application/x-{service}-result",
        headers={"Cache-Control": "no-cache"},
    )


@router.post("/{owner}/{name}/git-upload-pack")
async def upload_pack(owner: str, name: str, request: Request,
                      conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return await _rpc("git-upload-pack", owner, name, request, conn)


@router.post("/{owner}/{name}/git-receive-pack")
async def receive_pack(owner: str, name: str, request: Request,
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    return await _rpc("git-receive-pack", owner, name, request, conn)
