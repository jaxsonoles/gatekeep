"""Agent roles — the library of what an agent is for.

Every write here is `require_human`, and that is not caution about a settings
screen. A role holds the system prompt and the tool policy a run executes under,
so writing one is deciding what an agent may do. An agent able to edit its own
role has widened its own authority, which is the one thing rule 1 exists to
prevent — the same reason minting a token and approving a run are human-only.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import roles as rolelib
from ..auth import Actor, audit, current_actor, require_human
from ..db import get_db, now

router = APIRouter(prefix="/api/roles", tags=["roles"])


class RoleBody(BaseModel):
    slug: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    system_prompt: str = Field(default="", max_length=40000)
    model: str = Field(default="", max_length=80)
    effort: str = Field(default="", max_length=16)
    tools: str = Field(default="", max_length=1000)
    allowed_tools: str = Field(default="", max_length=1000)
    disallowed_tools: str = Field(default="", max_length=1000)
    max_budget_usd: float = Field(default=0, ge=0, le=1000)
    max_turns: int = Field(default=0, ge=0, le=1000)
    timeout_seconds: int = Field(default=0, ge=0, le=86400)
    restricted: bool = False
    write_scope: str = Field(default="none")


class ImportBody(BaseModel):
    # Text, never a path. See import_role().
    text: str = Field(min_length=1, max_length=60000)
    slug: str = Field(default="", max_length=48)


class RolePatch(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    system_prompt: str | None = Field(default=None, max_length=40000)
    model: str | None = Field(default=None, max_length=80)
    effort: str | None = Field(default=None, max_length=16)
    tools: str | None = Field(default=None, max_length=1000)
    allowed_tools: str | None = Field(default=None, max_length=1000)
    disallowed_tools: str | None = Field(default=None, max_length=1000)
    max_budget_usd: float | None = Field(default=None, ge=0, le=1000)
    max_turns: int | None = Field(default=None, ge=0, le=1000)
    timeout_seconds: int | None = Field(default=None, ge=0, le=86400)
    restricted: bool | None = None
    write_scope: str | None = None


def _check_scope(scope: str) -> str:
    if scope not in rolelib.WRITE_SCOPES:
        raise HTTPException(
            status_code=400,
            detail=f"write_scope must be one of {', '.join(rolelib.WRITE_SCOPES)}")
    return scope


def _load(conn: sqlite3.Connection, role_id: int, actor: Actor) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM agent_roles WHERE id=?", (role_id,)).fetchone()
    if row is None or row["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="role not found")
    return row


def role_json(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data.pop("owner_id", None)
    # Not "is this the shipped text" but "may the next boot still update it" —
    # a human edit clears the sha, and the UI needs to say which it is.
    data["edited"] = bool(row["builtin"]) and not row["source_sha"]
    return data


@router.get("")
def list_roles(actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db)):
    rows = conn.execute(
        """SELECT r.*, (SELECT COUNT(*) FROM agents a WHERE a.role_id = r.id)
                        AS agent_count
           FROM agent_roles r WHERE r.owner_id=? ORDER BY r.builtin DESC, r.slug""",
        (actor.user_id,)).fetchall()
    return {"roles": [role_json(r) for r in rows]}


@router.get("/importable")
def list_importable(actor: Actor = Depends(require_human)):
    """Claude Code subagent files on this machine that could become roles.

    Human-only because it reads the filesystem, and the path is fixed with no
    user input in it at all.
    """
    return {"dir": str(rolelib.IMPORT_DIR), "files": rolelib.importable()}


@router.post("/import", status_code=201)
def import_role(body: ImportBody, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db)):
    """Turn a Claude Code subagent definition into a role.

    The body carries the file's *text*, never a path. An endpoint that opened a
    path the caller chose would be a local-file-read primitive wearing a role
    importer's clothes.

    What arrives is closed as far as it goes — commits nothing, denied the tools
    that do damage — and opening it up is a separate deliberate edit. A foreign
    file never declared what gitit should let it write, so gitit must not guess.
    """
    slug = rolelib.slugify(body.slug) if body.slug else ""
    try:
        role = rolelib.import_role(body.text, slug or "imported")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # No slug given? Take the file's own `name`, which is what a subagent file
    # calls itself.
    slug = slug or rolelib.slugify(role["name"])
    if conn.execute("SELECT 1 FROM agent_roles WHERE owner_id=? AND slug=?",
                    (actor.user_id, slug)).fetchone():
        raise HTTPException(status_code=409, detail=f"role '{slug}' already exists")
    cols = ", ".join(("owner_id", *rolelib.COLUMNS, "created_at", "updated_at"))
    marks = ", ".join("?" * (len(rolelib.COLUMNS) + 3))
    cur = conn.execute(
        f"INSERT INTO agent_roles ({cols}) VALUES ({marks})",
        (actor.user_id, *(slug if c == "slug" else role[c] for c in rolelib.COLUMNS),
         now(), now()))
    audit(conn, actor, "role.import", None, f"{slug} (writes nothing)")
    return role_json(conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                  (cur.lastrowid,)).fetchone())


@router.get("/{role_id}")
def get_role(role_id: int, actor: Actor = Depends(current_actor),
             conn: sqlite3.Connection = Depends(get_db)):
    return role_json(_load(conn, role_id, actor))


@router.post("", status_code=201)
def create_role(body: RoleBody, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db)):
    _check_scope(body.write_scope)
    slug = rolelib.slugify(body.slug)
    if conn.execute("SELECT 1 FROM agent_roles WHERE owner_id=? AND slug=?",
                    (actor.user_id, slug)).fetchone():
        raise HTTPException(status_code=409, detail=f"role '{slug}' already exists")
    cur = conn.execute(
        """INSERT INTO agent_roles
               (owner_id, slug, name, description, system_prompt, model, effort,
                tools, allowed_tools, disallowed_tools, max_budget_usd, max_turns,
                timeout_seconds, restricted, write_scope, builtin, source_sha,
                created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,'',?,?)""",
        (actor.user_id, slug, body.name, body.description, body.system_prompt,
         body.model, body.effort, body.tools, body.allowed_tools,
         body.disallowed_tools, body.max_budget_usd, body.max_turns,
         body.timeout_seconds, int(body.restricted), body.write_scope,
         now(), now()))
    audit(conn, actor, "role.create", None, f"{slug} ({body.write_scope})")
    return role_json(conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                  (cur.lastrowid,)).fetchone())


@router.patch("/{role_id}")
def update_role(role_id: int, body: RolePatch, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db)):
    role = _load(conn, role_id, actor)
    fields, values = [], []
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            continue
        if key == "write_scope":
            _check_scope(value)
        fields.append(f"{key}=?")
        values.append(int(value) if key == "restricted" else value)
    if not fields:
        return role_json(role)
    # Clearing source_sha is what makes the edit stick: seed_roles only refreshes
    # a built-in whose sha still matches something it shipped.
    values += [now(), role_id]
    conn.execute(
        f"UPDATE agent_roles SET {', '.join(fields)}, source_sha='', updated_at=? "
        f"WHERE id=?", values)
    audit(conn, actor, "role.edit", None,
          f"{role['slug']}: {', '.join(f.rstrip('=?') for f in fields)}")
    return role_json(conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                  (role_id,)).fetchone())


@router.delete("/{role_id}", status_code=204)
def delete_role(role_id: int, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db)):
    role = _load(conn, role_id, actor)
    if role["builtin"]:
        # Deleting one would only mean it reappears on the next boot, so refuse
        # plainly rather than pretend.
        raise HTTPException(status_code=409,
                            detail="built-in roles cannot be deleted — edit it instead")
    conn.execute("DELETE FROM agent_roles WHERE id=?", (role_id,))
    audit(conn, actor, "role.delete", None, role["slug"])
