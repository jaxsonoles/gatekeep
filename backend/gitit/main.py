from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, roles as rolelib
from .auth import hash_password
from .db import cursor, init_db, now
from .gitcmd import GitError
from .worker import Worker
from .routers import agents, auth, boards, git_http, issues, repos, roles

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
    seed_roles()
    print(f"[gitit] data dir: {config.DATA_DIR}")

    worker = Worker() if config.WORKER_ENABLED else None
    if worker:
        worker.start()
    else:
        print("[gitit] worker off — set GITIT_WORKER=1 to execute agent runs")
    try:
        yield
    finally:
        if worker:
            worker.stop()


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
app.include_router(repos.router)
app.include_router(issues.router)
app.include_router(boards.router)
app.include_router(agents.router)
app.include_router(roles.router)
app.include_router(git_http.router)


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
