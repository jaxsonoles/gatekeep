"""Asking a repository's supervisor a question.

Reading a conversation needs read access to the repo, the same as an issue.
Starting one and sending to it are `require_human`: a turn spends money, and
rule 1's list is about authority rather than danger — an endpoint that lets a
token run up a bill on its own belongs on the human side of it.
"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import apps, chat, config, gitcmd
from ..access import (check_read, check_write, create_pull_row, git_dir,
                      load_repo)
from ..auth import Actor, audit, optional_actor, require_human
from ..db import get_db, now, retry_on_conflict
from ..pipeline import file_issue

router = APIRouter(prefix="/api/repos/{owner}/{name}", tags=["conversations"])

# The shipped supervisor. A slug rather than an id: the role library is seeded
# per user and is editable, so the one this resolves to is whichever supervisor
# that account currently has.
ASK_ROLE = "supervisor"
PLAN_ROLE = "planner"
ROLE_FOR_KIND = {"ask": ASK_ROLE, "plan": PLAN_ROLE}


class OpenBody(BaseModel):
    message: str = Field(min_length=1, max_length=20000)
    title: str = Field(default="", max_length=200)
    kind: str = Field(default="ask")

    @field_validator("kind")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in chat.KINDS:
            raise ValueError(f"kind must be one of {chat.KINDS}")
        return v


class SendBody(BaseModel):
    message: str = Field(min_length=1, max_length=20000)


def _msg_json(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["author"] = {"kind": d.pop("author_kind"), "name": d.pop("author_name"),
                   "id": d.pop("author_id", None)}
    raw = d.pop("proposal", "")
    d["proposal"] = chat.proposal_json(raw) if d.get("proposal_state") else None
    return d


def _convo_json(conn: sqlite3.Connection, row: sqlite3.Row,
                with_messages: bool = False) -> dict:
    d = dict(row)
    d.pop("run_policy", None)          # an internal snapshot, not page content
    d["budget_left"] = round(chat.budget_left(row), 4)
    d["budget_total"] = config.CHAT_MAX_BUDGET_USD
    d["message_count"] = conn.execute(
        "SELECT COUNT(*) FROM conversation_messages WHERE conversation_id=?",
        (row["id"],)).fetchone()[0]
    if with_messages:
        d["messages"] = [_msg_json(m) for m in conn.execute(
            """SELECT * FROM conversation_messages WHERE conversation_id=?
               ORDER BY seq""", (row["id"],)).fetchall()]
    return d


def _load(conn: sqlite3.Connection, repo: sqlite3.Row, number: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM conversations WHERE repo_id=? AND number=?",
                       (repo["id"], number)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such conversation")
    return row


def _pending(conn: sqlite3.Connection, conversation_id: int) -> bool:
    return conn.execute(
        """SELECT 1 FROM conversation_messages
           WHERE conversation_id=? AND state='pending'""",
        (conversation_id,)).fetchone() is not None


def _guard_send(conn: sqlite3.Connection, convo: sqlite3.Row) -> None:
    if convo["status"] != "open":
        raise HTTPException(status_code=409, detail="this conversation is closed")
    if _pending(conn, convo["id"]):
        raise HTTPException(status_code=409,
                            detail="the last question is still being answered")
    if chat.budget_left(convo) <= 0:
        raise HTTPException(
            status_code=409,
            detail=(f"this conversation has spent its "
                    f"${config.CHAT_MAX_BUDGET_USD:.2f} budget — start a new one"))


@router.get("/conversations")
def list_conversations(owner: str, name: str,
                       actor: Actor | None = Depends(optional_actor),
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    rows = conn.execute(
        "SELECT * FROM conversations WHERE repo_id=? ORDER BY updated_at DESC",
        (repo["id"],)).fetchall()
    return {"conversations": [_convo_json(conn, r) for r in rows]}


@router.post("/conversations", status_code=201)
@retry_on_conflict
def open_conversation(owner: str, name: str, body: OpenBody,
                      actor: Actor = Depends(require_human),
                      conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    role_slug = ROLE_FOR_KIND[body.kind]
    if chat.role_for(conn, repo["owner_id"], role_slug) is None:
        raise HTTPException(
            status_code=409,
            detail=f"no '{role_slug}' role in your library — restart gatekeep to seed it")

    # The first question doubles as the title when none was given: a list of
    # conversations named 'Conversation 4' tells the reader nothing.
    title = body.title.strip() or body.message.strip().splitlines()[0][:120]
    convo = chat.open_conversation(conn, actor, repo, body.kind, title, role_slug)
    pending = chat.send(conn, actor, convo, body.message)
    audit(conn, actor, "conversation.open", repo["id"],
          f"#{convo['number']} {title}")
    conn.commit()          # the thread opens its own connection and must see this
    chat.start_answer(pending["id"])
    return _convo_json(conn, _load(conn, repo, convo["number"]), with_messages=True)


@router.get("/conversations/{number}")
def get_conversation(owner: str, name: str, number: int,
                     actor: Actor | None = Depends(optional_actor),
                     conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_read(repo, actor)
    return _convo_json(conn, _load(conn, repo, number), with_messages=True)


@router.post("/conversations/{number}/messages", status_code=201)
def send_message(owner: str, name: str, number: int, body: SendBody,
                 actor: Actor = Depends(require_human),
                 conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    convo = _load(conn, repo, number)
    _guard_send(conn, convo)

    pending = chat.send(conn, actor, convo, body.message)
    audit(conn, actor, "conversation.ask", repo["id"], f"#{convo['number']}")
    conn.commit()
    chat.start_answer(pending["id"])
    return _convo_json(conn, _load(conn, repo, number), with_messages=True)


@router.post("/conversations/{number}/close")
def close_conversation(owner: str, name: str, number: int,
                       actor: Actor = Depends(require_human),
                       conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    convo = _load(conn, repo, number)
    conn.execute("UPDATE conversations SET status='closed', updated_at=? WHERE id=?",
                 (now(), convo["id"]))
    audit(conn, actor, "conversation.close", repo["id"], f"#{convo['number']}")
    return _convo_json(conn, _load(conn, repo, number))


@router.delete("/conversations/{number}", status_code=204)
def delete_conversation(owner: str, name: str, number: int,
                        actor: Actor = Depends(require_human),
                        conn: sqlite3.Connection = Depends(get_db, scope="function")):
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    convo = _load(conn, repo, number)
    conn.execute("DELETE FROM conversations WHERE id=?", (convo["id"],))
    audit(conn, actor, "conversation.delete", repo["id"], f"#{convo['number']}")


# --------------------------------------------------------------------------- #
# applying a plan
# --------------------------------------------------------------------------- #

def _message(conn: sqlite3.Connection, convo: sqlite3.Row,
             seq: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM conversation_messages WHERE conversation_id=? AND seq=?",
        (convo["id"], seq)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such message")
    return row


@router.post("/conversations/{number}/messages/{seq}/apply")
@retry_on_conflict
def apply_proposal(owner: str, name: str, number: int, seq: int,
                   actor: Actor = Depends(require_human),
                   conn: sqlite3.Connection = Depends(get_db, scope="function")):
    """Turn an approved proposal into a commit and a set of cards.

    gatekeep makes this commit, not the agent — the same act `create_repo` already
    performs when it seeds a README, and the reason a plan can land on the
    default branch without touching rule 6. The agent proposed text; a person
    pressed the button.
    """
    repo = load_repo(conn, owner, name)
    check_write(repo, actor)
    convo = _load(conn, repo, number)
    msg = _message(conn, convo, seq)

    if msg["proposal_state"] != "open":
        raise HTTPException(
            status_code=409,
            detail=("this proposal has already been applied"
                    if msg["proposal_state"] == "applied"
                    else "a newer proposal has replaced this one"))

    proposal = chat.proposal_json(msg["proposal"])
    if proposal is None:
        raise HTTPException(status_code=409, detail="this proposal did not parse")
    if proposal["errors"]:
        raise HTTPException(status_code=400,
                            detail="; ".join(proposal["errors"])[:400])

    gd = git_dir(repo)
    owner_row = conn.execute("SELECT * FROM users WHERE id=?",
                             (repo["owner_id"],)).fetchone()
    author = owner_row["display_name"] or owner_row["username"]
    email = owner_row["email"] or "local@gatekeep.local"
    summary = proposal["summary"] or "set the project up"

    branch, sha, pull_number = "", "", None
    if proposal["files"]:
        empty = not gd.exists() or gitcmd.is_empty(gd)
        if empty:
            # The repository's first commit. This is the one case where the
            # default branch is the right target, and it is a person's own
            # action that puts it there.
            branch = repo["default_branch"]
            files = proposal["files"]
            if repo["is_app"]:
                # Made from the dashboard template but planned first, so the
                # template is still owed: it lands under the plan's own
                # README and docs, as the commit create_repo would have made.
                files = {**apps.template_files(repo["name"], repo["description"]),
                         **files}
            sha = gitcmd.commit_files(gd, branch, files, author,
                                      email, "Initial commit")
            gitcmd.run(gd, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        else:
            # Anything else goes to its own branch and asks, because a repo
            # with history is one somebody is already working in.
            branch = f"plan/setup-{convo['number']}"
            parent = gitcmd.resolve(gd, repo["default_branch"])
            sha = gitcmd.commit_files(gd, branch, proposal["files"], author,
                                      email, f"docs: {summary}"[:72], parent)
            pull = create_pull_row(
                conn, repo, actor, f"Set up: {summary}"[:250],
                "Proposed by the planner and approved from the plan "
                f"conversation #{convo['number']}.", branch,
                repo["default_branch"])
            pull_number = pull["number"]

    # Each proposed task is an issue, which is what puts it in Backlog: the
    # planner's first week and a person's "New issue" are the same object,
    # and the Issues page is where a person reads either.
    cards, issues = [], []
    for card in proposal["cards"]:
        issue, card_number = file_issue(conn, repo, actor, card["title"],
                                        card["body"], on_board=True)
        issues.append(issue["number"])
        cards.append(card_number)

    conn.execute(
        "UPDATE conversation_messages SET proposal_state='applied' WHERE id=?",
        (msg["id"],))
    conn.execute("UPDATE repos SET updated_at=? WHERE id=?", (now(), repo["id"]))
    audit(conn, actor, "conversation.apply", repo["id"],
          f"#{convo['number']} — {len(proposal['files'])} file(s), "
          f"{len(cards)} card(s)")

    return {"branch": branch, "sha": sha, "pull_number": pull_number,
            "cards": cards, "issues": issues, "files": sorted(proposal["files"]),
            "conversation": _convo_json(conn, _load(conn, repo, number),
                                        with_messages=True)}
