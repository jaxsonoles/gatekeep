from __future__ import annotations

import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import chat, config, preview, roles as rolelib
from .auth import hash_password, verify_password
from .db import cursor, init_db, now
from .gitcmd import GitError
from .worker import Worker
from .routers import (agents, auth, boards, conversations, git_http, issues,
                      previews, repos, roles, users)


FRONTEND_DIST = config.ROOT / "frontend" / "dist"


def bootstrap_user() -> None:
    """First boot creates the single local account. Nothing else touches it."""
    with cursor() as conn:
        existing = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if existing:
            return
        conn.execute(
            """INSERT INTO users (username, email, display_name, password_hash,
                                  accent, is_admin, created_at)
               VALUES (?,?,?,?,?,1,?)""",
            (config.BOOTSTRAP_USER, config.BOOTSTRAP_EMAIL, config.BOOTSTRAP_USER,
             hash_password(config.BOOTSTRAP_PASSWORD), "violet", now()),
        )
        print(f"[gitit] created account '{config.BOOTSTRAP_USER}' "
              f"(password from GITIT_PASSWORD, default 'gitit')")


def guard_exposure() -> None:
    """Refuse to serve a reachable address while an account still has the
    shipped password. On loopback that default is a convenience; on a tailnet or
    a LAN it is the entire security model, and it is published in this file."""
    if config.host_is_loopback():
        return
    if not config.REQUIRE_LOGIN:
        # Anonymous reads of every internal repo, on an address other people
        # can reach: the one combination this flag exists to rule out.
        print(f"\n[gitit] refusing to serve {config.HOST} with GITIT_REQUIRE_LOGIN off.\n"
              f"        anonymous reads are for loopback only.\n", file=sys.stderr)
        raise RuntimeError("anonymous reads on a non-loopback bind")
    with cursor() as conn:

        rows = conn.execute("SELECT username, password_hash FROM users").fetchall()
    weak = [r["username"] for r in rows
            if verify_password(config.DEFAULT_PASSWORD, r["password_hash"])]
    if not weak:
        return
    print(
        f"\n[gitit] refusing to serve {config.HOST}: "
        f"{', '.join(weak)} still uses the default password.\n"
        f"        set one:  cd backend && .venv/bin/python -m gitit passwd "
        f"{weak[0]}\n"
        f"        or bind loopback:  GITIT_HOST=127.0.0.1\n",
        file=sys.stderr,
    )
    raise RuntimeError("default password on a non-loopback bind")


def seed_roles() -> None:
    """Install the shipped role library. Idempotent, and after bootstrap_user()
    because roles are owned by a user and init_db() runs before one exists."""
    with cursor() as conn:
        touched = rolelib.seed_roles(conn)
    if touched:
        print(f"[gitit] seeded {touched} agent role(s)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    init_db()
    bootstrap_user()
    guard_exposure()
    seed_roles()
    # Answers are produced on daemon threads, so none of them outlived the last
    # process. Anything still pending is orphaned, whatever its timestamp says.
    orphaned = chat.reconcile_pending()
    if orphaned:
        print(f"[gitit] failed {orphaned} unfinished answer(s) from a previous run")
    print(f"[gitit] data dir: {config.DATA_DIR}")

    worker = Worker() if config.WORKER_ENABLED else None
    if worker:
        worker.start()
    else:
        print("[gitit] worker off — set GITIT_WORKER=1 to execute agent runs")

    # Unconditional, unlike the worker: a preview is something a person started,
    # so it has to be cleaned up even on a forge that never executes runs.
    reaper = preview.Reaper()
    reaper.start()
    try:
        yield
    finally:
        if worker:
            worker.stop()
        reaper.stop()


app = FastAPI(title="gitit", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(GitError)
async def git_error_handler(request: Request, exc: GitError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_handler(request: Request, exc: sqlite3.IntegrityError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(repos.router)

app.include_router(issues.router)
app.include_router(boards.router)
app.include_router(conversations.router)
app.include_router(agents.router)
app.include_router(roles.router)
app.include_router(git_http.router)
# Before the SPA catch-all below, or /preview/{id}/… would be served index.html.
app.include_router(previews.router)

previews.attach_preview_referer(app)


@app.get("/api/health")
def health():
    return {"ok": True, "service": "gitit", "version": "0.1.0"}


# In production the built SPA is served from the same origin; in dev Vite does it.
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"),
              name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
