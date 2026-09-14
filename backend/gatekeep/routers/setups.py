"""Setups in Community Tools: publish a repository's pipeline, adopt one."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .. import community, setups
from ..access import load_repo
from ..auth import Actor, current_actor, require_human
from ..db import get_db

router = APIRouter(prefix="/api/setups", tags=["setups"])


class AdoptBody(BaseModel):
    target_repo_id: int


def _raise(exc: setups.SetupError) -> None:
    raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("")
def list_setups(actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function"),
                q: str = Query(default=""), topic: str = Query(default="")):
    return setups.catalog(conn, actor, q, topic)


@router.get("/{repo_id}")
def get_setup(repo_id: int, actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    try:
        repo = setups.readable(conn, actor, repo_id)
    except setups.SetupError as exc:
        _raise(exc)
    return setups.describe(conn, repo, mine=repo["owner_id"] == actor.user_id)


@router.put("/{owner}/{name}/publish")
def publish_setup(owner: str, name: str, body: community.PublishBody,
                  actor: Actor = Depends(require_human),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """List (or delist) this repository's setup. Human-only like every other
    publish: it shows the instructions of the roles on its stages to every
    account here, and lets them copy the lot."""
    repo = load_repo(conn, owner, name)
    if repo["owner_id"] != actor.user_id:
        # A private repo 404s through load_repo's caller normally; here the
        # owner check is the whole gate, and a stranger gets the same answer.
        raise HTTPException(status_code=404, detail="repository not found")
    try:
        setups.publish(conn, actor, repo, body.published, body.topics)
    except setups.SetupError as exc:
        _raise(exc)
    return setups.describe(conn, load_repo(conn, owner, name), mine=True)


@router.post("/{repo_id}/adopt", status_code=201)
def adopt_setup(repo_id: int, body: AdoptBody, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Copy a setup onto one of your repositories: its columns, closed copies
    of its stage roles with fresh agents, its notes and its budget. Never its
    commands."""
    try:
        src = setups.readable(conn, actor, repo_id)
    except setups.SetupError as exc:
        _raise(exc)
    target = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
        (body.target_repo_id,)).fetchone()
    if target is None or target["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="repository not found")
    try:
        return setups.adopt(conn, actor, src, target)
    except setups.SetupError as exc:
        _raise(exc)
