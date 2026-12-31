"""Kanban boards — where you watch the pipeline, not where you configure it.

A board belongs to a repo and is created on first use. Columns carry a *role*;
the names are yours to change, and gatekeep writes the column from what a run
did:

    backlog -> ready -> doing -> review -> done
    ^^^^^^^    ^^^^^    ^^^^^    ^^^^^^    ^^^^
    issues     queued   running  a pull    merged
    land here                    waits

An issue becomes a card in Backlog. A person sends the card to a *stage* — spec,
or straight to implement — and the run's progress moves it right. A landed
implement run is handed to the review agent by gatekeep; an approved review
opens the pull request. Merging the pull moves the card to Done and closes the
issue. The board's only settings are which agent each stage runs.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..access import check_read, check_write, load_repo
from ..pipeline import (GAP, SENDABLE, SIZED, STAGES, BudgetExceeded, _slug, _tail_position, _task_for,
                        backlog_column, check_blocker, check_budget, column_by_role,
                        dispatch_stage, ensure_board, in_flight, insert_card,
                        open_run, policy_for_agent)
from ..auth import Actor, audit, current_actor, optional_actor, require_human
from ..db import get_db, now

router = APIRouter(prefix="/api/repos/{owner}/{name}/board", tags=["board"])

ROLES = ("backlog", "ready", "doing", "review", "done", "plain")


class CardBody(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    body: str = Field(default="", max_length=20000)
    column_id: int | None = None
    agent_id: int | None = None
    issue_id: int | None = None


class CardPatch(BaseModel):
    title: str | None = Field(default=None, max_length=250)
    body: str | None = Field(default=None, max_length=20000)
    agent_id: int | None = None
    issue_id: int | None = None
    branch: str | None = Field(default=None, max_length=200)
    # The *number* of another card on this board, 0 to clear.
    blocked_by: int | None = Field(default=None, ge=0)
    # What this card's runs may cost together, 0 = no cap. A person's to set,
    # like every budget: a token holding board:write gets a 403 for it.
    budget_usd: float | None = Field(default=None, ge=0, le=100000)


class MoveBody(BaseModel):
    column_id: int
    index: int = Field(default=0, ge=0)


class ColumnBody(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    role: str = Field(default="plain")
    wip_limit: int = Field(default=0, ge=0, le=99)

    @property
    def clean_role(self) -> str:
        return self.role if self.role in ROLES else "plain"


class ColumnPatch(BaseModel):
    name: str | None = Field(default=None, max_length=48)
    role: str | None = None
    wip_limit: int | None = Field(default=None, ge=0, le=99)


class PipelineBody(BaseModel):
    spec_agent_id: int | None = None
    implement_agent_id: int | None = None
    review_agent_id: int | None = None
    # The builders a plan's size picks instead of implement; empty falls back.
    implement_small_agent_id: int | None = None
    implement_large_agent_id: int | None = None
    # The endpoint checker, run after a review approves on a repository with
    # a start command. Empty skips the hop.
    endpoints_agent_id: int | None = None


class DispatchBody(BaseModel):
    # '' is the pre-stage dispatch: any agent, lands in Review with a branch.
    stage: str = Field(default="", max_length=16)
    agent_id: int | None = None
    branch: str = Field(default="", max_length=200)
    task: str = Field(default="", max_length=4000)
    # A person's narrowing of this one run: the budget is capped at the role's,
    # the model is theirs to pick. A token gets a 403 for either.
    model: str = Field(default="", max_length=96)
    max_budget_usd: float = Field(default=0, ge=0, le=1000)


def card_json(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["author"] = {"kind": d.pop("author_kind"), "name": d.pop("author_name"),
                   "id": None}
    return d


def _load_card(conn: sqlite3.Connection, board_id: int, number: int) -> sqlite3.Row:
    row = conn.execute(
        """SELECT c.*, a.name AS agent_name, r.status AS run_status,
                  r.verify_status AS verify_status,
                  i.number AS issue_number, i.state AS issue_state, p.state AS pull_state,
                  bl.number AS blocked_by_number, blc.role AS blocker_role
           FROM cards c
           LEFT JOIN agents a     ON a.id = c.agent_id
           LEFT JOIN agent_runs r ON r.id = c.run_id
           LEFT JOIN issues i     ON i.id = c.issue_id
           LEFT JOIN boards bo    ON bo.id = c.board_id
           LEFT JOIN pulls p      ON p.repo_id = bo.repo_id
                                 AND p.number = c.pull_number
           LEFT JOIN cards bl     ON bl.id = c.blocked_by
           LEFT JOIN board_columns blc ON blc.id = bl.column_id
           WHERE c.board_id=? AND c.number=?""", (board_id, number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="card not found")
    return row


def _own_column(conn: sqlite3.Connection, board_id: int, column_id: int) -> sqlite3.Row:
    col = conn.execute("SELECT * FROM board_columns WHERE id=? AND board_id=?",
                       (column_id, board_id)).fetchone()
    if col is None:
        raise HTTPException(status_code=400, detail="unknown column")
    return col


# --------------------------------------------------------------------------- #
# read
# --------------------------------------------------------------------------- #

def _own_issue(conn: sqlite3.Connection, repo_id: int, issue_id: int) -> None:
    """A linked issue's text goes into the card's runs and their reports go
    back onto it, so it has to be this repository's."""
    if not conn.execute("SELECT 1 FROM issues WHERE id=? AND repo_id=?",
                        (issue_id, repo_id)).fetchone():
        raise HTTPException(status_code=400, detail="unknown issue")


@router.get("")
def get_board(owner: str, name: str, actor: Actor | None = Depends(optional_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    board = ensure_board(conn, repo["id"])
    columns = conn.execute(
        "SELECT * FROM board_columns WHERE board_id=? ORDER BY position, id",
        (board["id"],)).fetchall()
    cards = conn.execute(
        """SELECT c.*, a.name AS agent_name, r.status AS run_status,
                  r.verify_status AS verify_status,
                  i.number AS issue_number, i.state AS issue_state, p.state AS pull_state,
                  bl.number AS blocked_by_number, blc.role AS blocker_role
           FROM cards c
           LEFT JOIN agents a     ON a.id = c.agent_id
           LEFT JOIN agent_runs r ON r.id = c.run_id
           LEFT JOIN issues i     ON i.id = c.issue_id
           LEFT JOIN boards bo    ON bo.id = c.board_id
           LEFT JOIN pulls p      ON p.repo_id = bo.repo_id
                                 AND p.number = c.pull_number
           LEFT JOIN cards bl     ON bl.id = c.blocked_by
           LEFT JOIN board_columns blc ON blc.id = bl.column_id
           WHERE c.board_id=? ORDER BY c.position, c.id""",
        (board["id"],)).fetchall()
    return {
        "board": dict(board),
        "columns": [dict(c) for c in columns],
        "cards": [card_json(c) for c in cards],
    }


# --------------------------------------------------------------------------- #
# cards
# --------------------------------------------------------------------------- #

@router.post("/cards", status_code=201)
def create_card(owner: str, name: str, body: CardBody,
                actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])

    if body.column_id is not None:
        col = _own_column(conn, board["id"], body.column_id)
    else:
        col = backlog_column(conn, board["id"])
        if col is None:
            raise HTTPException(status_code=400, detail="board has no columns")

    if body.agent_id is not None:
        owns = conn.execute("SELECT 1 FROM agents WHERE id=? AND owner_id=?",
                            (body.agent_id, repo["owner_id"])).fetchone()
        if not owns:
            raise HTTPException(status_code=400, detail="unknown agent")
    if body.issue_id is not None:
        _own_issue(conn, repo["id"], body.issue_id)

    card = insert_card(conn, repo_id=repo["id"], board_id=board["id"],
                       column_id=col["id"], title=body.title, body=body.body,
                       actor=actor, agent_id=body.agent_id,
                       issue_id=body.issue_id)
    return card_json(conn.execute(
        """SELECT c.*, a.name AS agent_name, NULL AS run_status,
                  NULL AS verify_status,
                  NULL AS issue_number, NULL AS issue_state, NULL AS pull_state
           FROM cards c LEFT JOIN agents a ON a.id = c.agent_id
           WHERE c.id=?""", (card["id"],)).fetchone())


@router.patch("/cards/{number}")
def patch_card(owner: str, name: str, number: int, body: CardPatch,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    card = _load_card(conn, board["id"], number)

    fields, values = [], []
    for key in ("title", "body", "branch"):
        val = getattr(body, key)
        if val is not None:
            fields.append(f"{key} = ?"); values.append(val)
    if body.agent_id is not None:
        if body.agent_id and not conn.execute(
                "SELECT 1 FROM agents WHERE id=? AND owner_id=?",
                (body.agent_id, repo["owner_id"])).fetchone():
            raise HTTPException(status_code=400, detail="unknown agent")
        fields.append("agent_id = ?"); values.append(body.agent_id or None)
    if body.issue_id is not None:
        if body.issue_id:
            _own_issue(conn, repo["id"], body.issue_id)
        fields.append("issue_id = ?"); values.append(body.issue_id or None)
    if body.blocked_by is not None:
        blocker_id = None
        if body.blocked_by:
            if body.blocked_by == card["number"]:
                raise HTTPException(status_code=400, detail="a card cannot block itself")
            blocker = conn.execute(
                "SELECT id FROM cards WHERE board_id=? AND number=?",
                (board["id"], body.blocked_by)).fetchone()
            if blocker is None:
                raise HTTPException(status_code=400,
                                    detail=f"no card #{body.blocked_by} on this board")
            blocker_id = blocker["id"]
        fields.append("blocked_by = ?"); values.append(blocker_id)
    if body.budget_usd is not None:
        if actor.kind != "user":
            raise HTTPException(status_code=403,
                                detail="only a person can set a card's budget")
        fields.append("budget_usd = ?"); values.append(float(body.budget_usd))

    if fields:
        # Named before `updated_at` joins them, so the audit line says what the
        # writer actually asked to change.
        changed = ", ".join(f.split(" =")[0] for f in fields)
        fields.append("updated_at = ?"); values.append(now())
        values.append(card["id"])
        conn.execute(f"UPDATE cards SET {', '.join(fields)} WHERE id=?", values)
        if body.blocked_by is not None:
            audit(conn, actor, "card.block", repo["id"],
                  f"#{number} " + (f"blocked by #{body.blocked_by}" if body.blocked_by
                                   else "unblocked"))
        if body.budget_usd is not None:
            audit(conn, actor, "card.budget", repo["id"],
                  f"#{number} " + (f"${body.budget_usd:.2f}" if body.budget_usd else "cleared"))
        audit(conn, actor, "card.edit", repo["id"], f"#{number} {changed}")
    return card_json(_load_card(conn, board["id"], number))


@router.post("/cards/{number}/move")
def move_card(owner: str, name: str, number: int, body: MoveBody,
              actor: Actor = Depends(current_actor),
              conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    card = _load_card(conn, board["id"], number)
    col = _own_column(conn, board["id"], body.column_id)

    # WIP limits are advisory on the source of truth but enforced here, because
    # a limit nobody enforces is a decoration.
    if col["wip_limit"] and col["id"] != card["column_id"]:
        in_col = conn.execute("SELECT COUNT(*) FROM cards WHERE column_id=?",
                              (col["id"],)).fetchone()[0]
        if in_col >= col["wip_limit"]:
            raise HTTPException(
                status_code=409,
                detail=f"'{col['name']}' is at its WIP limit of {col['wip_limit']}")

    peers = [r for r in conn.execute(
        "SELECT id, position FROM cards WHERE column_id=? ORDER BY position, id",
        (col["id"],)).fetchall() if r["id"] != card["id"]]
    idx = max(0, min(body.index, len(peers)))
    before = peers[idx - 1]["position"] if idx > 0 else None
    after = peers[idx]["position"] if idx < len(peers) else None
    if before is None and after is None:
        pos = GAP
    elif before is None:
        pos = after - GAP
    elif after is None:
        pos = before + GAP
    else:
        pos = (before + after) / 2

    conn.execute("UPDATE cards SET column_id=?, position=?, updated_at=? WHERE id=?",
                 (col["id"], pos, now(), card["id"]))
    audit(conn, actor, "card.move", repo["id"], f"#{number} -> {col['name']}")
    return card_json(_load_card(conn, board["id"], number))


@router.delete("/cards/{number}")
def delete_card(owner: str, name: str, number: int,
                actor: Actor = Depends(current_actor),
                conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    card = _load_card(conn, board["id"], number)
    # The run would outlive the card: card_id goes NULL, the CLI keeps going,
    # and it holds the worker's slot and the repository's turn with nothing on
    # the board left to stop it from. Stop is human-only, so removing a card
    # must not become a way for a board:write token to end a run either.
    if in_flight(conn, card):
        raise HTTPException(
            status_code=409,
            detail=f"card #{number} has run #{card['run_id']} in flight — "
                   "stop the run first")
    conn.execute("DELETE FROM cards WHERE id=?", (card["id"],))
    audit(conn, actor, "card.delete", repo["id"], f"#{number}")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# columns
# --------------------------------------------------------------------------- #

@router.post("/columns", status_code=201)
def create_column(owner: str, name: str, body: ColumnBody,
                  actor: Actor = Depends(current_actor),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    pos = (conn.execute("SELECT MAX(position) FROM board_columns WHERE board_id=?",
                        (board["id"],)).fetchone()[0] or 0) + 1
    cur = conn.execute(
        """INSERT INTO board_columns (board_id, name, position, role, wip_limit,
                                      created_at) VALUES (?,?,?,?,?,?)""",
        (board["id"], body.name, pos, body.clean_role, body.wip_limit, now()))
    audit(conn, actor, "column.create", repo["id"],
          f"{body.name} ({body.clean_role})")
    return dict(conn.execute("SELECT * FROM board_columns WHERE id=?",
                             (cur.lastrowid,)).fetchone())


@router.patch("/columns/{column_id}")
def patch_column(owner: str, name: str, column_id: int, body: ColumnPatch,
                 actor: Actor = Depends(current_actor),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    _own_column(conn, board["id"], column_id)
    fields, values = [], []
    if body.name is not None:
        fields.append("name = ?"); values.append(body.name)
    if body.role is not None:
        fields.append("role = ?"); values.append(
            body.role if body.role in ROLES else "plain")
    if body.wip_limit is not None:
        fields.append("wip_limit = ?"); values.append(body.wip_limit)
    if fields:
        values.append(column_id)
        conn.execute(f"UPDATE board_columns SET {', '.join(fields)} WHERE id=?", values)
        # The role especially: it is what gatekeep moves cards by, so a change
        # to it changes which cards get claimed, and that must be readable.
        audit(conn, actor, "column.update", repo["id"],
              f"column {column_id}: "
              + ", ".join(f.split(" =")[0] for f in fields))
    return dict(conn.execute("SELECT * FROM board_columns WHERE id=?",
                             (column_id,)).fetchone())


@router.delete("/columns/{column_id}")
def delete_column(owner: str, name: str, column_id: int,
                  actor: Actor = Depends(current_actor),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "board:write")
    board = ensure_board(conn, repo["id"])
    _own_column(conn, board["id"], column_id)
    held = conn.execute("SELECT COUNT(*) FROM cards WHERE column_id=?",
                        (column_id,)).fetchone()[0]
    if held:
        raise HTTPException(status_code=409,
                            detail="move the cards out of this column first")
    conn.execute("DELETE FROM board_columns WHERE id=?", (column_id,))
    audit(conn, actor, "column.delete", repo["id"], f"column {column_id}")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# dispatch — the handoff from board to agent
# --------------------------------------------------------------------------- #


@router.put("/pipeline")
def set_pipeline(owner: str, name: str, body: PipelineBody,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Name the agent each stage runs.

    Human-only, and deliberately not part of the board or column PATCH — the
    same reasoning that keeps `verify_cmd` out of the repo PATCH. Those need
    only 'board:write', a scope an agent legitimately holds; if these fields
    lived there, an agent could name itself the reviewer of its own work, or
    put an implementing agent behind a button.

    The review agent is the one that matters most: naming it is standing
    consent for gatekeep to open a review run after every implement run, so it
    is recorded against the person who did it.
    """
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    board = ensure_board(conn, repo["id"])
    slots = (*STAGES, *(f"implement_{size}" for size in SIZED))
    chosen = {slot: getattr(body, f"{slot}_agent_id") or None for slot in slots}
    for slot, agent_id in chosen.items():
        if agent_id and not conn.execute(
                "SELECT 1 FROM agents WHERE id=? AND owner_id=?",
                (agent_id, repo["owner_id"])).fetchone():
            raise HTTPException(status_code=400,
                                detail=f"unknown {slot.replace('_', ' ')} agent")
    conn.execute(
        """UPDATE boards SET spec_agent_id=?, implement_agent_id=?, review_agent_id=?,
                             implement_small_agent_id=?, implement_large_agent_id=?,
                             endpoints_agent_id=?
           WHERE id=?""",
        (chosen["spec"], chosen["implement"], chosen["review"],
         chosen["implement_small"], chosen["implement_large"], chosen["endpoints"],
         board["id"]))
    audit(conn, actor, "board.pipeline", repo["id"],
          ", ".join(f"{slot} #{agent_id}" if agent_id else f"{slot} off"
                    for slot, agent_id in chosen.items()))
    return dict(conn.execute("SELECT * FROM boards WHERE id=?",
                             (board["id"],)).fetchone())


@router.post("/cards/{number}/dispatch", status_code=201)
def dispatch_card(owner: str, name: str, number: int, body: DispatchBody,
                  actor: Actor = Depends(current_actor),
                  conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Send a card to a stage. Creates the run the worker will execute and
    queues the card in Ready; the worker moves it to In progress on claim."""
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "runs:write")
    board = ensure_board(conn, repo["id"])
    card = _load_card(conn, board["id"], number)
    if body.stage and body.stage not in SENDABLE:
        # `endpoints` is gatekeep's own hop: it boots an app on this machine,
        # and that is never a button, least of all one a token can press.
        raise HTTPException(status_code=400,
                            detail=f"stage must be one of {', '.join(SENDABLE)}")
    narrow = {"model": body.model, "max_budget_usd": body.max_budget_usd}
    if any(narrow.values()) and actor.kind != "user":
        raise HTTPException(status_code=403,
                            detail="only a person can set a run's model or budget "
                                   "at dispatch")
    try:
        run = dispatch_stage(conn, repo, board, card, body.stage, actor,
                             body.agent_id, body.branch, body.task, narrow)
    except ValueError as exc:
        # A conflict with the board's state, not a bad request: in flight,
        # blocked, or over budget. The person reads the reason either way.
        text = str(exc)
        conflict = ("in flight" in text or "blocked by" in text
                    or isinstance(exc, BudgetExceeded))
        raise HTTPException(status_code=409 if conflict else 400, detail=text) from exc
    return {"run": dict(run), "card": card_json(_load_card(conn, board["id"], number))}


@router.post("/claim")
def claim_card(owner: str, name: str,
               actor: Actor = Depends(current_actor),
               conn: sqlite3.Connection = Depends(get_db, scope="function"),
               agent_id: int | None = Query(default=None)):
    """Pull the next Ready card and open a run for it.

    This is the endpoint an external coding-agent loop polls: it takes the top
    card in the `ready` column that is either unassigned or assigned to the
    calling agent, and hands back the task to work on.
    """
    repo = load_repo(conn, owner, name)
    check_write(repo, actor, "runs:write")
    board = ensure_board(conn, repo["id"])

    who = actor.id if actor.kind == "agent" else agent_id
    if not who:
        raise HTTPException(status_code=400,
                            detail="pass agent_id when claiming as a user")
    if not conn.execute("SELECT 1 FROM agents WHERE id=? AND owner_id=?",
                        (who, repo["owner_id"])).fetchone():
        raise HTTPException(status_code=400, detail="unknown agent")

    ready = column_by_role(conn, board["id"], "ready")
    if ready is None:
        raise HTTPException(status_code=409, detail="this board has no 'ready' column")
    try:
        check_budget(conn, repo)
    except BudgetExceeded as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # A blocked card is skipped, not refused: the loop asked for work, and the
    # next card down may be free.
    card = conn.execute(
        """SELECT * FROM cards
           WHERE column_id=? AND run_id IS NULL AND (agent_id IS NULL OR agent_id=?)
             AND (blocked_by IS NULL OR blocked_by IN
                  (SELECT c2.id FROM cards c2 JOIN board_columns bc ON bc.id = c2.column_id
                   WHERE bc.role = 'done'))
           ORDER BY position, id LIMIT 1""", (ready["id"], who)).fetchone()
    if card is None:
        return {"card": None, "run": None}

    branch = card["branch"] or f"agent/card-{card['number']}-{_slug(card['title'])}"
    policy = policy_for_agent(conn, who)
    task = _task_for(conn, card, repo, branch, policy)
    run = open_run(conn, actor, repo, card, who, branch, task, policy)
    doing = column_by_role(conn, board["id"], "doing")
    if doing:
        conn.execute("UPDATE cards SET column_id=?, position=?, updated_at=? WHERE id=?",
                     (doing["id"], _tail_position(conn, doing["id"]), now(), card["id"]))
    audit(conn, actor, "card.claim", repo["id"], f"#{card['number']} -> run #{run['id']}")
    return {"card": card_json(_load_card(conn, board["id"], card["number"])),
            "run": dict(run), "task": task, "branch": branch}
