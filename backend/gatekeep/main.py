from __future__ import annotations

import os
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import automations as automationslib
from . import (chat, claudecode, config, deploy, hostaccount, notify, preview,
               roles as rolelib, tailnet)
from .auth import Actor, hash_password, link_account, verify_password
from .db import cursor, init_db, now
from .gitcmd import GitError
from . import worker as workerlib
from .worker import Worker
from .routers import (agents, apps as apps_router, auth, automations, boards, claude,
                      connectors as connectors_router, conversations, deploy as deploy_router, git_http, issues,
                      notify as notify_router, pin as pin_router, previews,
                      relay as relay_router, repos, roles, server,
                      setups as setups_router, users)


FRONTEND_DIST = config.ROOT / "frontend" / "dist"


def bootstrap_user() -> None:
    """First boot creates the single local account. Nothing else touches it.

    Not under system auth, where accounts are the server's and the first one
    arrives by signing in."""
    if config.system_auth():
        return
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
        print(f"[gatekeep] created account '{config.BOOTSTRAP_USER}' "
              f"(password from GATEKEEP_PASSWORD, default 'gatekeep')")


def guard_exposure() -> None:
    """Refuse to serve a reachable address while an account still has the
    shipped password. On loopback that default is a convenience; on a tailnet or
    a LAN it is the entire security model, and it is published in this file."""
    if config.system_auth() and os.geteuid() == 0:
        # Root would make every account's password checkable and every account
        # impersonable — and would run every verify and preview command as
        # root. The sudoers drop-in grants the narrow version of this.
        print("\n[gatekeep] refusing to run as root with GATEKEEP_AUTH=system.\n"
              "        run it as an ordinary account; see deploy/sudoers.gatekeep.\n",
              file=sys.stderr)
        raise RuntimeError("system auth as root")
    if config.host_is_loopback():
        return
    if config.system_auth():
        # These are the server's own passwords now, and gatekeep speaks plain
        # HTTP. Reach it through an SSH tunnel or `tailscale serve`, which
        # terminate TLS and forward to loopback.
        print(f"\n[gatekeep] refusing to serve {config.HOST} with GATEKEEP_AUTH=system.\n"
              f"        server passwords would cross the network in the clear.\n"
              f"        bind 127.0.0.1 and use an SSH tunnel or tailscale serve.\n",
              file=sys.stderr)
        raise RuntimeError("system auth on a non-loopback bind")
    if not config.REQUIRE_LOGIN:
        # Anonymous reads of every internal repo, on an address other people
        # can reach: the one combination this flag exists to rule out.
        print(f"\n[gatekeep] refusing to serve {config.HOST} with GATEKEEP_REQUIRE_LOGIN off.\n"
              f"        anonymous reads are for loopback only.\n", file=sys.stderr)
        raise RuntimeError("anonymous reads on a non-loopback bind")
    with cursor() as conn:

        rows = conn.execute("SELECT username, password_hash FROM users").fetchall()
    weak = [r["username"] for r in rows
            if verify_password(config.DEFAULT_PASSWORD, r["password_hash"])]
    if not weak:
        return
    print(
        f"\n[gatekeep] refusing to serve {config.HOST}: "
        f"{', '.join(weak)} still uses the default password.\n"
        f"        set one:  cd backend && .venv/bin/python -m gatekeep passwd "
        f"{weak[0]}\n"
        f"        or bind loopback:  GATEKEEP_HOST=127.0.0.1\n",
        file=sys.stderr,
    )
    raise RuntimeError("default password on a non-loopback bind")


def link_process_account() -> None:
    """Carry an existing gatekeep over to system auth without locking its owner out.

    The account gatekeep runs as gets the oldest unlinked admin, once, if nobody is
    linked to it yet. That grants nothing new: whoever is that account on this
    server already owns the database and every repository in it.
    """
    if not config.system_auth():
        return
    account = hostaccount.process_account()
    if hostaccount.refusal(account):
        return
    with cursor() as conn:
        if conn.execute("SELECT 1 FROM users WHERE os_user = ?",
                        (account.name,)).fetchone():
            return
        row = conn.execute(
            """SELECT id, username FROM users WHERE os_user IS NULL AND is_admin = 1
               ORDER BY id LIMIT 1""").fetchone()
        if row is None:
            return
        link_account(conn, row["id"], account.name,
                     Actor(kind="system", id=0, name="gatekeep", user_id=row["id"]),
                     "first boot under system auth")
    print(f"[gatekeep] linked '{row['username']}' to the server account "
          f"'{account.name}' — sign in with that account's password")


def seed_roles() -> None:
    """Install the shipped role library. Idempotent, and after bootstrap_user()
    because roles are owned by a user and init_db() runs before one exists."""
    with cursor() as conn:
        touched = rolelib.seed_roles(conn)
    if touched:
        print(f"[gatekeep] seeded {touched} agent role(s)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    init_db()
    bootstrap_user()
    guard_exposure()
    link_process_account()
    seed_roles()
    # Answers are produced on daemon threads, so none of them outlived the last
    # process. Anything still pending is orphaned, whatever its timestamp says.
    orphaned = chat.reconcile_pending()
    if orphaned:
        print(f"[gatekeep] failed {orphaned} unfinished answer(s) from a previous run")
    print(f"[gatekeep] data dir: {config.DATA_DIR}")

    # The thread always runs; the switch is what it checks on every poll. An
    # admin flips it under Server without a restart, and GATEKEEP_WORKER is the
    # default until they have — still off, so a fresh checkout executes nothing.
    worker = Worker()
    worker.start()
    if not workerlib.enabled():
        print("[gatekeep] worker off — turn it on under Server, "
              "or set GATEKEEP_WORKER=1 as the default")

    # Unconditional, unlike the worker: a preview is something a person started,
    # so it has to be cleaned up even on a forge that never executes runs.
    reaper = preview.Reaper()
    reaper.start()
    # Also unconditional: a phone message is about a run somebody is waiting on,
    # whichever process ends up executing it. GATEKEEP_NOTIFY=0 is the off switch.
    notifier = notify.Notifier() if config.NOTIFY_ENABLED else None
    if notifier:
        notifier.start()
    # Unconditional too: the switch is GATEKEEP_AUTOMATIONS, checked on every
    # tick the same way the worker checks its own, so it can be flipped back
    # on without a restart.
    scheduler = automationslib.Scheduler()
    scheduler.start()

    # The deployer's first sweep brings back every enabled deployment a
    # reboot took down, and adopts the ones a mere restart left running.
    deployer = deploy.Deployer()
    deploy.install(deployer)
    deployer.start()
    if not deploy.instance_enabled():
        print("[gatekeep] deploy off — turn it on under Server, "
              "or set GATEKEEP_DEPLOY=1 as the default")
    else:
        problem = tailnet.preflight()
        if problem:
            print(f"[gatekeep] deploy: {problem}")
    try:
        yield
    finally:
        if worker:
            worker.stop()
        reaper.stop()
        if notifier:
            notifier.stop()
        scheduler.stop()
        # Deployments are left running on purpose: see deploy.Deployer.
        deployer.stop()
        deploy.install(None)
        claudecode.forget()


app = FastAPI(title="gatekeep", version="0.1.0", lifespan=lifespan)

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
app.include_router(notify_router.router)
app.include_router(pin_router.router)
app.include_router(server.router)
app.include_router(claude.router)
app.include_router(repos.router)

app.include_router(issues.router)
app.include_router(boards.router)
app.include_router(conversations.router)
app.include_router(agents.router)
app.include_router(relay_router.router)
app.include_router(setups_router.router)
app.include_router(roles.router)
app.include_router(automations.router)
app.include_router(git_http.router)
app.include_router(deploy_router.router)
app.include_router(apps_router.router)
app.include_router(connectors_router.router)
# Before the SPA catch-all below, or /preview/{id}/… would be served index.html.
app.include_router(previews.router)

previews.attach_preview_referer(app)


@app.get("/api/health")
def health():
    return {"ok": True, "service": "gatekeep", "version": "0.1.0"}


def dist_file(full_path: str) -> Path | None:
    """The built file a URL names, or None. Checked once resolved: `..` leaves
    the build and `//etc/passwd` arrives absolute, which replaces it — and
    this route answers before anybody has signed in."""
    candidate = FRONTEND_DIST / full_path
    if not full_path or not candidate.is_file():
        return None
    candidate = candidate.resolve()
    return candidate if candidate.is_relative_to(FRONTEND_DIST.resolve()) else None


# In production the built SPA is served from the same origin; in dev Vite does it.
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"),
              name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        return FileResponse(dist_file(full_path) or FRONTEND_DIST / "index.html")
