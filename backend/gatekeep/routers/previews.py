"""Quick start: the preview API, and the proxy that puts the app on screen.

Two halves that answer to different rules.

The API is human-only throughout. Starting a preview executes the repository's
own shell command on the host, outside the permission mode that bounds an agent
— that is authority, and authority needs a person (rule 1). No scope widens an
agent into it, deliberately: there is no ``preview:write``.

The proxy is a read path, but a narrower one than the repository's own. Source
you have published is content; a preview is a live process holding this
machine's filesystem and network, so viewing one requires a signed-in user who
could read the repo, never an anonymous visitor to a public one.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import config, gitcmd, preview
from ..access import check_read, load_repo, repo_json
from ..auth import Actor, audit, current_actor, optional_actor, require_human
from ..db import get_db, now

router = APIRouter(tags=["previews"])

# The only prefix a preview's referrer cannot claim, because it is already the
# preview's own — see attach_preview_referer(). Everything else is fair game on
# purpose: an app's /api/ is the app's, not gatekeep's.
RESERVED_PREFIXES = ("/preview/",)


class StartBody(BaseModel):
    ref: str = Field(min_length=1, max_length=255)


class PreviewCmdBody(BaseModel):
    preview_cmd: str = Field(default="", max_length=500)


def _owned(conn: sqlite3.Connection, owner: str, name: str, actor: Actor) -> sqlite3.Row:
    """The owner, full stop. Composing or saving the start command never
    crosses accounts."""
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)          # a private repo 404s before it 403s (rule 4)
    if actor.user_id != repo["owner_id"]:
        raise HTTPException(status_code=403, detail="not your repository")
    return repo


def _startable(conn: sqlite3.Connection, owner: str, name: str,
               actor: Actor) -> tuple[sqlite3.Row, bool]:
    """Who may run this repo's command, and whether it runs sandboxed.

    The owner's own repo runs as it always has. Anyone else's must be published
    — the owner's explicit yes — and runs inside bwrap, or not at all: there is
    no configuration under which a stranger's command runs unsandboxed. 403 not
    404 past check_read, because a readable repo's existence is no secret.
    """
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    if actor.user_id == repo["owner_id"]:
        sandboxed = config.PREVIEW_SANDBOX == "always"
    else:
        if config.PREVIEW_SANDBOX == "off":
            raise HTTPException(status_code=403,
                                detail="previews of other people's repositories "
                                       "are off on this instance")
        if not repo["published"] or repo["is_private"]:
            raise HTTPException(status_code=403,
                                detail="this repository is not published for quick start")
        sandboxed = True
    if sandboxed and not preview.sandbox_available():
        raise HTTPException(status_code=403,
                            detail="this instance cannot sandbox a preview — "
                                   "bwrap is missing or cannot build a namespace")
    return repo, sandboxed


def _own_row(repo: sqlite3.Row, row: sqlite3.Row | None, actor: Actor) -> sqlite3.Row:
    """A preview belongs to whoever started it, and to the repo's owner."""
    if (row is None or row["repo_id"] != repo["id"]
            or (row["started_by"] != actor.user_id and actor.user_id != repo["owner_id"])):
        raise HTTPException(status_code=404, detail="preview not found")
    return row



# --------------------------------------------------------------------------- #
# the start command
# --------------------------------------------------------------------------- #

@router.put("/api/repos/{owner}/{name}/preview-cmd")
def set_preview_cmd(owner: str, name: str, body: PreviewCmdBody,
                    actor: Actor = Depends(require_human),
                    conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Set how this repository starts itself.

    Its own endpoint rather than a field on the repo PATCH, for the same reason
    verify_cmd has one: this is arbitrary shell execution on the host, and
    reaching it through the general PATCH would hand it to any token holding
    'repo:write'.
    """
    repo = _owned(conn, owner, name, actor)
    command = body.preview_cmd.strip()
    conn.execute("UPDATE repos SET preview_cmd=?, updated_at=? WHERE id=?",
                 (command, now(), repo["id"]))
    # The command stays out of the detail: the activity feed is readable by
    # anyone who can read the repo, and the command is owner-only.
    audit(conn, actor, "repo.preview_cmd", repo["id"],
          "set" if command else "cleared")
    return repo_json(load_repo(conn, owner, name), actor=actor)


# --------------------------------------------------------------------------- #
# previews
# --------------------------------------------------------------------------- #

@router.get("/api/repos/{owner}/{name}/preview-suggestions")
def preview_suggestions(owner: str, name: str, ref: str = "",
                        actor: Actor = Depends(require_human),
                        conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Start commands gatekeep would try for this ref, and the port one would get.

    Human-only for the same reason the command itself is: this reads a ref's
    manifests and composes shell, and the answer is one click from being saved
    as host execution. Suggestions come from gatekeep's own templates — see the
    note over preview.suggest_commands — so a branch cannot write its own
    command line into this response.
    """
    repo = _owned(conn, owner, name, actor)
    ref = ref or repo["default_branch"]
    if not gitcmd.REF_RE.match(ref):
        raise HTTPException(status_code=400, detail="invalid ref")
    gd = gitcmd.repo_path(repo["owner_name"], repo["name"])
    suggestions = [] if gitcmd.is_empty(gd) else preview.suggest_commands(gd, ref)
    return {
        "ref": ref,
        "suggestions": suggestions,
        "next_port": preview.next_free_port(),
        "free_ports": preview.free_port_count(),
        "preview_host": config.PREVIEW_HOST,
    }


@router.get("/api/repos/{owner}/{name}/previews")
def list_previews(owner: str, name: str, actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, sandboxed = _startable(conn, owner, name, actor)
    rows = preview.recent_for_repo(conn, repo["id"])
    mine = actor.user_id == repo["owner_id"]
    if not mine:
        # A visitor sees their own previews of it, not the owner's.
        rows = [r for r in rows if r["started_by"] == actor.user_id]
    return {
        "previews": [preview.to_json(r) for r in rows],
        "configured": bool(repo["preview_cmd"]),
        "max": config.PREVIEW_MAX,
        "idle_seconds": config.PREVIEW_IDLE_SECONDS,
        "mine": mine,
        "sandboxed": sandboxed,
    }


@router.post("/api/repos/{owner}/{name}/previews", status_code=201)
async def start_preview(owner: str, name: str, body: StartBody,
                        actor: Actor = Depends(require_human),
                        conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Start the repository's command against one ref.

    Returns as soon as the process exists; the row says 'starting' until it
    accepts a connection. Blocking here would mean a spinner for as long as the
    app's own boot takes, and no log to watch while it does.
    """
    repo, sandboxed = _startable(conn, owner, name, actor)
    if not gitcmd.REF_RE.match(body.ref):
        raise HTTPException(status_code=400, detail="invalid ref")
    try:
        row = await run_in_threadpool(
            preview.start, repo, body.ref, actor.user_id, actor.name, sandboxed)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    audit(conn, actor, "preview.start", repo["id"],
          f"#{row['id']} {body.ref}{' (sandboxed)' if sandboxed else ''}")
    return preview.to_json(row)


@router.delete("/api/repos/{owner}/{name}/previews/{preview_id}")
async def stop_preview(owner: str, name: str, preview_id: int,
                       actor: Actor = Depends(require_human),
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo, _ = _startable(conn, owner, name, actor)
    row = _own_row(repo, preview.get(conn, preview_id), actor)
    stopped = await run_in_threadpool(preview.stop, preview_id, "stopped by hand")
    audit(conn, actor, "preview.stop", repo["id"], f"#{preview_id} {row['ref']}")
    return preview.to_json(stopped) if stopped else {"ok": True}


@router.get("/api/repos/{owner}/{name}/previews/{preview_id}/log")
def preview_log(owner: str, name: str, preview_id: int,
                max_bytes: int = Query(default=16000, ge=200, le=200_000),
                actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The tail of the start command's own output.

    The starter's, like the process that produced it: an unsandboxed start
    command's stdout is where a stack trace naming local paths comes out. A
    visitor's sandboxed log can only name sandbox paths and repo content they
    can already read.
    """
    repo, _ = _startable(conn, owner, name, actor)
    row = _own_row(repo, preview.get(conn, preview_id), actor)
    # For a CLI the log *is* the preview, so reading it is the equivalent of the
    # proxy traffic that keeps a web one alive. Without this the idle reaper
    # would stop the very thing you are sitting there watching.
    if row["kind"] == "cli" and row["status"] in preview.LIVE:
        preview.touch(preview_id)
    return {"preview": preview.to_json(row), "log": preview.tail_log(row, max_bytes)}


# --------------------------------------------------------------------------- #
# the proxy
# --------------------------------------------------------------------------- #

PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


@router.api_route("/preview/{preview_id}", methods=PROXY_METHODS,
                  include_in_schema=False)
@router.api_route("/preview/{preview_id}/{path:path}", methods=PROXY_METHODS,
                  include_in_schema=False)
async def proxy(preview_id: int, request: Request, path: str = "",
                actor: Actor | None = Depends(optional_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = preview.get(conn, preview_id)
    if row is None:
        raise HTTPException(status_code=404, detail="preview not found")
    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
           FROM repos r JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
        (row["repo_id"],)).fetchone()
    if repo is None:
        raise HTTPException(status_code=404, detail="preview not found")
    # A live process is not repository content. The viewer has to be the
    # signed-in person who started it (or the repo's owner), so making source
    # internal never publishes a server along with it — and a visitor's
    # preview closes the moment the repo is unpublished or made private.
    if actor is None or actor.kind != "user":
        raise HTTPException(status_code=404, detail="preview not found")
    if actor.user_id != repo["owner_id"]:
        if actor.user_id != row["started_by"] or repo["is_private"] or not repo["published"]:
            raise HTTPException(status_code=404, detail="preview not found")
    if row["status"] != "running":
        raise HTTPException(
            status_code=409,
            detail=f"this preview is {row['status']}" +
                   (f" — {row['detail']}" if row["detail"] else ""))
    if row["kind"] != "web":
        raise HTTPException(
            status_code=409,
            detail="this command never opened a port — there is no page to "
                   "show, only its output")

    body = await request.body()
    try:
        status, headers, payload = await run_in_threadpool(
            preview.forward, row, request.method, f"/{path}",
            request.url.query, list(request.headers.items()), body)
    except preview.ProxyError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    await run_in_threadpool(preview.touch, preview_id)
    response = Response(content=payload, status_code=status)
    # raw_headers, not the mapping: an app can send several Set-Cookie lines and
    # a dict would keep only the last one.
    response.raw_headers.extend(
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers)
    return response


# --------------------------------------------------------------------------- #
# absolute paths
# --------------------------------------------------------------------------- #

def attach_preview_referer(app) -> None:
    """Route a preview's absolute-path requests back to it.

    A page served at ``/preview/3/`` resolves its *relative* links under that
    prefix on its own. Its absolute ones do not: ``<link href="/style.css">``
    and ``fetch("/api/stations")`` ask gatekeep for ``/style.css``, which is the
    SPA's catch-all, and the app renders unstyled with every call failing.
    Rewriting the HTML would only fix the markup and never the fetches.

    The referrer says where the request came from, and a same-site request
    sends the full path, so a request referred by ``/preview/3/anything`` is
    that preview's — whatever the path. That last part is the whole point:
    ``/api/stations`` from inside a preview is the app's API, not gatekeep's, and
    reserving gatekeep's own prefixes here would break every app that has one.
    Nothing collides, because a gatekeep page never carries a preview referrer.

    It cuts the other way too, and usefully. A previewed app cannot reach
    gatekeep's API from its own pages at all: those requests carry its referrer
    and land back on itself. Together with the session cookie being stripped on
    the way through, a branch's code gets no purchase on the forge running it.
    """
    import re

    from_preview = re.compile(r"^/preview/(\d+)(?:/|$)")

    @app.middleware("http")
    async def _preview_referer(request: Request, call_next):
        path = request.url.path
        if not path.startswith(RESERVED_PREFIXES):
            referer = request.headers.get("referer", "")
            if referer:
                try:
                    from urllib.parse import urlsplit
                    match = from_preview.match(urlsplit(referer).path)
                except ValueError:
                    match = None
                if match:
                    # Mutating the scope re-targets routing, which happens after
                    # the middleware stack — the request reaches proxy() as if it
                    # had been addressed there.
                    request.scope["path"] = f"/preview/{match.group(1)}{path}"
                    request.scope["raw_path"] = request.scope["path"].encode()
        return await call_next(request)
