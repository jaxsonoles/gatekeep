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

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from .. import community
from .. import roles as rolelib
from ..auth import Actor, audit, current_actor, require_human
from ..db import get_db, now

router = APIRouter(prefix="/api/roles", tags=["roles"])

SCOPES = ("mine", "community")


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
    fallback_model: str = Field(default="", max_length=500)
    advisor: str = Field(default="", max_length=96)
    autocompact: str = Field(default="", max_length=16)
    prompt_mode: str = Field(default="append", max_length=16)
    exclude_dynamic_prompt: bool = False
    permission_mode: str = Field(default="", max_length=32)
    permission_prompts: str = Field(default="", max_length=8)
    allow_subagents: bool = False
    subagents: str = Field(default="", max_length=rolelib.TEXT_LIMIT)
    subagent_prompt: str = Field(default="", max_length=rolelib.TEXT_LIMIT)
    forward_subagent_text: bool = False
    json_schema: str = Field(default="", max_length=rolelib.TEXT_LIMIT)
    include_hook_events: bool = False
    no_session_persistence: bool = False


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
    fallback_model: str | None = Field(default=None, max_length=500)
    advisor: str | None = Field(default=None, max_length=96)
    autocompact: str | None = Field(default=None, max_length=16)
    prompt_mode: str | None = Field(default=None, max_length=16)
    exclude_dynamic_prompt: bool | None = None
    permission_mode: str | None = Field(default=None, max_length=32)
    permission_prompts: str | None = Field(default=None, max_length=8)
    allow_subagents: bool | None = None
    subagents: str | None = Field(default=None, max_length=rolelib.TEXT_LIMIT)
    subagent_prompt: str | None = Field(default=None, max_length=rolelib.TEXT_LIMIT)
    forward_subagent_text: bool | None = None
    json_schema: str | None = Field(default=None, max_length=rolelib.TEXT_LIMIT)
    include_hook_events: bool | None = None
    no_session_persistence: bool | None = None


def _check_scope(scope: str) -> str:
    if scope not in rolelib.WRITE_SCOPES:
        raise HTTPException(
            status_code=400,
            detail=f"write_scope must be one of {', '.join(rolelib.WRITE_SCOPES)}")
    return scope


def _checked(values: dict[str, Any]) -> dict[str, Any]:
    """Every CLI option in `values`, normalised, or a 400 naming the problem."""
    out = dict(values)
    try:
        for key, value in values.items():
            if key in rolelib.OPTIONS:
                out[key] = rolelib.check_option(key, value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return out


def _check_combination(role: dict[str, Any]) -> None:
    problem = rolelib.combination_error(role)
    if problem:
        raise HTTPException(status_code=400, detail=problem)


def _load(conn: sqlite3.Connection, role_id: int, actor: Actor) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM agent_roles WHERE id=?", (role_id,)).fetchone()
    if row is None or row["owner_id"] != actor.user_id:
        raise HTTPException(status_code=404, detail="role not found")
    return row


def _readable(conn: sqlite3.Connection, role_id: int, actor: Actor) -> sqlite3.Row:
    """A role you own, or one somebody published. Read only — every write path
    still goes through `_load`.

    An unpublished role belonging to someone else 404s rather than 403s, the
    same reasoning as rule 4: a status code must not say that it exists.
    """
    row = conn.execute(
        """SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
           FROM agent_roles r JOIN users u ON u.id = r.owner_id
           WHERE r.id = ?""", (role_id,)).fetchone()
    if row is None or (row["owner_id"] != actor.user_id and not row["published"]):
        raise HTTPException(status_code=404, detail="role not found")
    return row


def role_json(row: sqlite3.Row, *, mine: bool = True,
              light: bool = False) -> dict[str, Any]:
    data = dict(row)
    data.pop("owner_id", None)
    # Not "is this the shipped text" but "may the next boot still update it" —
    # a human edit clears the sha, and the UI needs to say which it is.
    data["edited"] = bool(row["builtin"]) and not row["source_sha"]
    data["published"] = bool(row["published"])
    data["topics"] = community.split_topics(row["topics"])
    data["mine"] = mine
    if light:
        # The instructions are by far the biggest column on the row, and the
        # catalog lists every published role on the instance. Reading one is a
        # click away, and reading one before adopting it is the point.
        data.pop("system_prompt", None)
    return data


def _catalog(conn: sqlite3.Connection, actor: Actor, q: str,
             topic: str) -> dict[str, Any]:
    """Roles other accounts published, plus the ones you published yourself.

    Yours are handed back separately rather than mixed in, the same shape the
    repo catalog settled on: withholding them entirely reads as a failed
    publish on an instance where you are the only account.
    """
    if actor.kind != "user":
        # A token does not browse what other people shared — the same stance
        # `repos._visible` takes, where an agent actor sees only its owner's.
        return {"roles": [], "topics": [], "yours": []}
    if topic and not community.TOPIC_RE.match(topic):
        return {"roles": [], "topics": [], "yours": []}

    where = ["r.published = 1", "r.owner_id != ?"]
    args: list[Any] = [actor.user_id]
    if topic:
        where.append(community.topic_clause("r"))
        args.append(f"%,{topic},%")
    rows = conn.execute(
        f"""SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
            FROM agent_roles r JOIN users u ON u.id = r.owner_id
            WHERE {' AND '.join(where)} ORDER BY r.updated_at DESC""",
        args).fetchall()
    if q:
        rows = [r for r in rows if community.matches(r, q, "name", "description")]
    yours = conn.execute(
        """SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
           FROM agent_roles r JOIN users u ON u.id = r.owner_id
           WHERE r.owner_id = ? AND r.published = 1 ORDER BY r.slug""",
        (actor.user_id,)).fetchall()
    return {"roles": [role_json(r, mine=False, light=True) for r in rows],
            "topics": community.topic_counts(rows),
            "yours": [role_json(r, light=True) for r in yours]}


@router.get("")
def list_roles(actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               scope: str = Query(default="mine"), q: str = Query(default=""),
               topic: str = Query(default="")):
    if scope not in SCOPES:
        raise HTTPException(status_code=400, detail=f"scope must be one of {SCOPES}")
    if scope == "community":
        return _catalog(conn, actor, q, topic)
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
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Turn a Claude Code subagent definition into a role.

    The body carries the file's *text*, never a path. An endpoint that opened a
    path the caller chose would be a local-file-read primitive wearing a role
    importer's clothes.

    What arrives is closed as far as it goes — commits nothing, denied the tools
    that do damage — and opening it up is a separate deliberate edit. A foreign
    file never declared what gatekeep should let it write, so gatekeep must not guess.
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
             conn: sqlite3.Connection = Depends(get_db, scope="function")):
    row = _readable(conn, role_id, actor)
    return role_json(row, mine=row["owner_id"] == actor.user_id)


@router.get("/{role_id}/export")
def export_role(role_id: int, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """The role as a file: the same format Import reads, so a role travels
    between installs by hand. Anything you can read here you can download."""
    row = _readable(conn, role_id, actor)
    text = rolelib.render_role_file(row)
    return Response(content=text, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="{row["slug"]}.md"'})


@router.put("/{role_id}/publish")
def publish_role(role_id: int, body: community.PublishBody,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """List (or delist) this role under Community Tools.

    Its own human-only endpoint rather than a field on the PATCH, the same shape
    a repo's publish takes and for a stronger reason: a listed role hands every
    other account the instructions and the tool policy their runs would execute
    under. That is authority leaving this account, so it does not ride in on a
    general edit.
    """
    role = _load(conn, role_id, actor)
    if body.published and role["builtin"] and role["source_sha"]:
        # Still the shipped text: seeding already put this exact role in every
        # account on the instance, so listing it would only be noise.
        raise HTTPException(
            status_code=400,
            detail="this is a built-in role, and every account here already has "
                   "it — edit it first, then publish your version")
    topics = community.normalise_topics(body.topics)
    conn.execute(
        "UPDATE agent_roles SET published=?, topics=?, updated_at=? WHERE id=?",
        (int(body.published), ",".join(topics), now(), role_id))
    audit(conn, actor, "role.publish" if body.published else "role.unpublish",
          None, f"{role['slug']}: {', '.join(topics)}" if topics else role["slug"])
    return role_json(conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                  (role_id,)).fetchone())


@router.post("/{role_id}/adopt", status_code=201)
def adopt_role(role_id: int, actor: Actor = Depends(require_human),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Copy a published role into your own library.

    Human-only because the result is a role, and writing a role is deciding what
    an agent may do (rule 1). What lands is a copy, closed the way an import is
    — commits nothing, pre-approves nothing — so a stranger's file never decides
    what your runs are allowed to leave behind.
    """
    src = _readable(conn, role_id, actor)
    if src["owner_id"] == actor.user_id:
        raise HTTPException(status_code=409, detail="this role is already yours")
    new_id = rolelib.adopt(conn, actor.user_id, src)
    row = conn.execute("SELECT * FROM agent_roles WHERE id=?", (new_id,)).fetchone()
    audit(conn, actor, "role.adopt", None,
          f"{row['slug']} from {src['owner_name']} (writes nothing)")
    return role_json(row)


@router.post("", status_code=201)
def create_role(body: RoleBody, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    _check_scope(body.write_scope)
    slug = rolelib.slugify(body.slug)
    if conn.execute("SELECT 1 FROM agent_roles WHERE owner_id=? AND slug=?",
                    (actor.user_id, slug)).fetchone():
        raise HTTPException(status_code=409, detail=f"role '{slug}' already exists")
    role = _checked(body.model_dump())
    _check_combination(role)
    role.update(slug=slug, builtin=0, source_sha="")
    cols = ", ".join(("owner_id", *rolelib.COLUMNS, "created_at", "updated_at"))
    marks = ", ".join("?" * (len(rolelib.COLUMNS) + 3))
    cur = conn.execute(
        f"INSERT INTO agent_roles ({cols}) VALUES ({marks})",
        (actor.user_id, *(role[c] for c in rolelib.COLUMNS), now(), now()))
    audit(conn, actor, "role.create", None, f"{slug} ({body.write_scope})")
    return role_json(conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                  (cur.lastrowid,)).fetchone())


@router.patch("/{role_id}")
def update_role(role_id: int, body: RolePatch, actor: Actor = Depends(require_human),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    role = _load(conn, role_id, actor)
    changes = _checked({k: v for k, v in body.model_dump(exclude_unset=True).items()
                        if v is not None})
    if "write_scope" in changes:
        _check_scope(changes["write_scope"])
    if not changes:
        return role_json(role)
    _check_combination({**dict(role), **changes})
    fields = [f"{key}=?" for key in changes]
    values = list(changes.values())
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
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    role = _load(conn, role_id, actor)
    if role["builtin"]:
        # Deleting one would only mean it reappears on the next boot, so refuse
        # plainly rather than pretend.
        raise HTTPException(status_code=409,
                            detail="built-in roles cannot be deleted — edit it instead")
    conn.execute("DELETE FROM agent_roles WHERE id=?", (role_id,))
    audit(conn, actor, "role.delete", None, role["slug"])
