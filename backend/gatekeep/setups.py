"""Sharing a repository's setup: the pipeline as a recipe.

The reusable part of a project is not its code, which is cloned, but how it
is worked: the board's columns, the roles behind each stage, the notes every
run is told, the budget. That is what a setup is, and Community Tools lists
it as a fourth kind beside repositories, roles and agents.

Publishing is a flag on the repository, human-only like the other three. What
the catalog shows is composed from the live board and roles at read time —
there is no copy to fall out of date — and what an adopter takes is a copy
onto a repository of their own:

* columns come across as written, onto a board that has no cards yet;
* each stage's role is copied through `roles.close_role`, so it arrives able
  to commit nothing and pre-approving nothing, and a fresh agent is made for
  it — an agent is an account, so nothing of the author's crosses;
* the notes and the budget come across as text and a number;
* the commands never do. A setup, verify or start command is shell a person
  would run on their own machine, and rule 13 says a command a human is one
  click from saving is gatekeep's sentence, never someone else's.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from . import community, pipeline, roles
from .auth import Actor, audit
from .db import now

STAGES = pipeline.STAGES


class SetupError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _stage_roles(conn: sqlite3.Connection, board: sqlite3.Row) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for stage in STAGES:
        agent_id = board[f"{stage}_agent_id"]
        if not agent_id:
            out[stage] = None
            continue
        row = conn.execute(
            """SELECT a.name AS agent_name, a.model AS agent_model, ro.*
               FROM agents a LEFT JOIN agent_roles ro ON ro.id = a.role_id
               WHERE a.id = ?""", (agent_id,)).fetchone()
        if row is None:
            out[stage] = None
            continue
        role = None
        if row["id"] is not None:
            role = {c: row[c] for c in roles.COLUMNS if c not in ("builtin", "source_sha")}
            role["id"] = row["id"]
        out[stage] = {"agent_name": row["agent_name"], "agent_model": row["agent_model"],
                      "role": role}
    return out


def describe(conn: sqlite3.Connection, repo: sqlite3.Row, *, light: bool = False,
             mine: bool = False) -> dict[str, Any]:
    """The setup as the catalog shows it. `light` leaves the role instructions
    out for the list; the detail carries them, because reading a role before
    you run under it is the point."""
    board = pipeline.ensure_board(conn, repo["id"])
    columns = conn.execute(
        "SELECT name, role, wip_limit FROM board_columns WHERE board_id=? ORDER BY position, id",
        (board["id"],)).fetchall()
    stages = _stage_roles(conn, board)
    if light:
        for s in stages.values():
            if s and s["role"]:
                s["role"] = {k: v for k, v in s["role"].items() if k != "system_prompt"}
    return {
        "repo_id": repo["id"], "name": repo["name"], "owner": repo["owner_name"],
        "owner_accent": repo["owner_accent"] if "owner_accent" in repo.keys() else "",
        "full_name": f"{repo['owner_name']}/{repo['name']}",
        "description": repo["description"],
        "topics": community.split_topics(repo["setup_topics"]),
        "published": bool(repo["setup_published"]), "mine": mine,
        "columns": [dict(c) for c in columns],
        "stages": stages,
        "has_setup_cmd": bool(repo["setup_cmd"]),
        "has_verify_cmd": bool(repo["verify_cmd"]),
        "has_preview_cmd": bool(repo["preview_cmd"]),
        "agent_notes": repo["agent_notes"],
        "budget_usd_month": repo["budget_usd_month"],
        "updated_at": repo["updated_at"],
    }


def _repos(conn: sqlite3.Connection, where: str, args: list) -> list[sqlite3.Row]:
    return conn.execute(
        f"""SELECT r.*, u.username AS owner_name, u.accent AS owner_accent
            FROM repos r JOIN users u ON u.id = r.owner_id
            WHERE {where} ORDER BY r.updated_at DESC""", args).fetchall()


def catalog(conn: sqlite3.Connection, actor: Actor, q: str, topic: str) -> dict[str, Any]:
    """Setups other accounts published, plus your own published ones apart."""
    if actor.kind != "user":
        return {"setups": [], "topics": [], "yours": []}
    if topic and not community.TOPIC_RE.match(topic):
        return {"setups": [], "topics": [], "yours": []}
    where = ["r.setup_published = 1", "r.is_private = 0", "r.owner_id != ?"]
    args: list[Any] = [actor.user_id]
    if topic:
        where.append(community.topic_clause("r").replace("r.topics", "r.setup_topics"))
        args.append(f"%,{topic},%")
    rows = _repos(conn, " AND ".join(where), args)
    if q:
        rows = [r for r in rows
                if q.lower() in (r["name"] or "").lower()
                or q.lower() in (r["description"] or "").lower()
                or q.lower() in r["setup_topics"]]
    yours = _repos(conn, "r.setup_published = 1 AND r.owner_id = ?", [actor.user_id])
    topic_rows = [{"topics": r["setup_topics"]} for r in rows]
    return {"setups": [describe(conn, r, light=True) for r in rows],
            "topics": community.topic_counts(topic_rows),  # type: ignore[arg-type]
            "yours": [describe(conn, r, light=True, mine=True) for r in yours]}


def readable(conn: sqlite3.Connection, actor: Actor, repo_id: int) -> sqlite3.Row:
    """A setup you own, or one somebody published. Anything else does not
    exist (rule 4)."""
    rows = _repos(conn, "r.id = ?", [repo_id])
    repo = rows[0] if rows else None
    if repo is None or (repo["owner_id"] != actor.user_id
                        and not (repo["setup_published"] and not repo["is_private"])):
        raise SetupError(404, "setup not found")
    return repo


def publish(conn: sqlite3.Connection, actor: Actor, repo: sqlite3.Row,
            published: bool, topics: list[str]) -> None:
    if published and repo["is_private"]:
        raise SetupError(400, "a private repository's setup cannot be published — "
                              "make it internal first")
    clean = community.normalise_topics(topics)
    conn.execute("UPDATE repos SET setup_published=?, setup_topics=?, updated_at=? WHERE id=?",
                 (int(published), ",".join(clean), now(), repo["id"]))
    audit(conn, actor, "repo.setup_publish" if published else "repo.setup_unpublish",
          repo["id"], ", ".join(clean))


def _free_name(conn: sqlite3.Connection, owner_id: int, name: str) -> str:
    candidate, n = name[:60], 2
    while conn.execute("SELECT 1 FROM agents WHERE owner_id=? AND name=?",
                       (owner_id, candidate)).fetchone():
        candidate = f"{name[:60]}-{n}"
        n += 1
    return candidate


def adopt(conn: sqlite3.Connection, actor: Actor, src: sqlite3.Row,
          target: sqlite3.Row) -> dict[str, Any]:
    """Copy `src`'s setup onto `target`, a repository the actor owns.

    The target's board must be empty of cards: columns are replaced, and a
    card on a column that is about to go would be a card with nowhere to be.
    """
    if target["owner_id"] != actor.user_id:
        raise SetupError(404, "repository not found")
    if src["id"] == target["id"]:
        raise SetupError(409, "that is the same repository")
    board = pipeline.ensure_board(conn, target["id"])
    cards = conn.execute("SELECT COUNT(*) AS n FROM cards WHERE board_id=?",
                         (board["id"],)).fetchone()["n"]
    if cards:
        raise SetupError(409, f"the board of {target['name']} has {cards} card(s); "
                              "a setup is copied onto an empty board")

    src_board = pipeline.ensure_board(conn, src["id"])
    columns = conn.execute(
        "SELECT name, role, wip_limit FROM board_columns WHERE board_id=? ORDER BY position, id",
        (src_board["id"],)).fetchall()
    conn.execute("DELETE FROM board_columns WHERE board_id=?", (board["id"],))
    for i, c in enumerate(columns):
        conn.execute(
            """INSERT INTO board_columns (board_id, name, position, role, wip_limit, created_at)
               VALUES (?,?,?,?,?,?)""",
            (board["id"], c["name"], i, c["role"], c["wip_limit"], now()))

    made_roles: list[str] = []
    made_agents: list[str] = []
    unset: list[str] = []
    stages = _stage_roles(conn, src_board)
    for stage in STAGES:
        info = stages[stage]
        if not info:
            unset.append(stage)
            conn.execute(f"UPDATE boards SET {stage}_agent_id=NULL WHERE id=?", (board["id"],))
            continue
        role_id = None
        if info["role"]:
            role_row = conn.execute("SELECT * FROM agent_roles WHERE id=?",
                                    (info["role"]["id"],)).fetchone()
            if role_row is not None:
                role_id = roles.adopt(conn, actor.user_id, role_row)
                made_roles.append(conn.execute(
                    "SELECT slug FROM agent_roles WHERE id=?", (role_id,)).fetchone()["slug"])
        name = _free_name(conn, actor.user_id, info["agent_name"])
        cur = conn.execute(
            """INSERT INTO agents (owner_id, name, description, provider, model,
                                   role_id, status, created_at)
               VALUES (?,?,?,?,?,?, 'idle', ?)""",
            (actor.user_id, name, f"{stage} agent from {src['owner_name']}/{src['name']}",
             "claude-code", info["agent_model"] or "", role_id, now()))
        conn.execute(f"UPDATE boards SET {stage}_agent_id=? WHERE id=?",
                     (cur.lastrowid, board["id"]))
        made_agents.append(name)

    # Text and a number cross; commands never do (rule 13).
    conn.execute(
        """UPDATE repos SET agent_notes=?, budget_usd_month=?, updated_at=? WHERE id=?""",
        (src["agent_notes"], src["budget_usd_month"], now(), target["id"]))
    audit(conn, actor, "repo.setup_adopt", target["id"],
          f"from {src['owner_name']}/{src['name']}: {len(columns)} columns, "
          f"{len(made_agents)} agents, {len(made_roles)} roles")
    return {"columns": len(columns), "agents": made_agents, "roles": made_roles,
            "stages_unset": unset,
            "commands": "not copied — set the setup, verify and start commands yourself"}
