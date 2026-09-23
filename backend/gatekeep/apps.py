"""Apps: a small personal web tool, from one sentence to the tailnet.

New app is one human act. It seeds gatekeep's template, saves gatekeep's own
start and check commands (rule 13: fixed strings, nothing from a branch),
names a planner and a builder on the board, files one issue from the
sentence and sends it to Plan. The plan builds itself (rule 22), the check
passes or it does not, and a pull waits. Deploy on the app page is the
second human act: the PIN, a merge of that pull, and the tailnet switch.

An app's secrets live here too (`app_env`). They are the owner's, set on the
app page and never read back. They reach exactly two kinds of process: the
deployment's start command and a preview the owner started. Never an agent
run, a setup command, a check, a visitor's preview or the phone (rule 30).
"""
from __future__ import annotations

import ast
import re
import shlex
import sqlite3
from pathlib import Path
from typing import Any

from . import config, gitcmd, pipeline
from .auth import Actor, audit
from .db import now, retry_on_conflict

TEMPLATE_DIR = Path(__file__).parent / "templates" / "webapp"
SMOKE_SOURCE = (Path(__file__).parent / "smoke.py").read_text(encoding="utf-8")

PREVIEW_CMD = "python3 -m app"
VERIFY_CMD = "python3 -m unittest -q"

PLANNER = ("App planner", "spec")
BUILDER = ("App builder", "app")
# The plan sizes each build (rule 22). Small falls back to App builder, which
# is already the cheap tier; large gets the strongest model and room to finish.
BUILDER_LARGE = ("App builder (large)", "implement-large")
# The last check before a pull opens: boots the head and calls its routes.
# An app always has a start command, so the hop always applies to one.
CHECKER = ("App checker", "endpoints")

ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# What gatekeep itself sets, or what would change how the process starts
# rather than what it knows. A secret by one of these names would silently
# lose to gatekeep's value or, worse, win over it.
RESERVED_ENV = {"PORT", "HOST", "APP_DATA_DIR", "PATH", "HOME", "USER", "SHELL",
                "PWD", "LANG", "TZ", "TMPDIR"}
RESERVED_PREFIXES = ("GATEKEEP_", "ANTHROPIC_", "CLAUDE_", "PYTHON", "LD_", "GIT_")
MAX_SECRETS = 32


def template_files(name: str, idea: str) -> dict[str, str]:
    """The template as {path: text}. README is the only file that takes the
    person's words, and it takes them as text, never into anything that runs."""
    files = {}
    for path in sorted(TEMPLATE_DIR.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(TEMPLATE_DIR).as_posix()
        files[rel] = path.read_text(encoding="utf-8")
    files["README.md"] = files["README.md"].replace("{name}", name).replace(
        "{idea}", idea.strip() or "A small web app.")
    return files


# gatekeep's boot check as one shell command. Passed as source like
# hostside.py, so it runs the same as whichever account runs the check, and
# never saved in `verify_cmd`: a check the owner can edit away, or the branch
# can rewrite, is not the check that the page says passed.
SMOKE_CMD = f"python3 -I -c {shlex.quote(SMOKE_SOURCE)}"


def check_command(repo: sqlite3.Row, command: str) -> str:
    """The check a run is judged by, as one command: the owner's followed by
    gatekeep's boot check for an app. `checks.plan` is the same answer as a
    list, which is what the worker runs now; this stays for the one-command
    callers."""
    if not repo["is_app"]:
        return command
    return f"{command} && {SMOKE_CMD}" if command else SMOKE_CMD


# --------------------------------------------------------------------------- #
# secrets
# --------------------------------------------------------------------------- #

def env_name_error(name: str) -> str | None:
    if not ENV_NAME_RE.match(name):
        return "a name is capital letters, digits and _, starting with a letter"
    if name in RESERVED_ENV or name.startswith(RESERVED_PREFIXES):
        return f"{name} is set by gatekeep and cannot be a secret"
    return None


def secret_names(conn: sqlite3.Connection, repo_id: int) -> list[str]:
    return [r["name"] for r in conn.execute(
        "SELECT name FROM app_env WHERE repo_id=? ORDER BY name", (repo_id,))]


def set_secret(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor,
               name: str, value: str) -> None:
    """Raises ValueError with the sentence to show. Audited by name only."""
    problem = env_name_error(name)
    if problem:
        raise ValueError(problem)
    names = secret_names(conn, repo["id"])
    if name not in names and len(names) >= MAX_SECRETS:
        raise ValueError(f"an app keeps at most {MAX_SECRETS} secrets")
    conn.execute(
        """INSERT INTO app_env (repo_id, name, value, updated_at) VALUES (?,?,?,?)
           ON CONFLICT(repo_id, name) DO UPDATE SET value=excluded.value,
                                                   updated_at=excluded.updated_at""",
        (repo["id"], name, value, now()))
    audit(conn, actor, "app.secret.set", repo["id"], name)


def delete_secret(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor,
                  name: str) -> bool:
    gone = conn.execute("DELETE FROM app_env WHERE repo_id=? AND name=?",
                        (repo["id"], name)).rowcount
    if gone:
        audit(conn, actor, "app.secret.delete", repo["id"], name)
    return bool(gone)


def secret_env(conn: sqlite3.Connection, repo_id: int) -> dict[str, str]:
    """The values, for the start command of a process the owner runs. The only
    reader of `value` in gatekeep."""
    return {r["name"]: r["value"] for r in conn.execute(
        "SELECT name, value FROM app_env WHERE repo_id=?", (repo_id,))}


def data_dir(repo_id: int) -> Path:
    """Kept across every redeploy, and never removed by gatekeep: it is the
    app's state, and a reset is the owner's decision."""
    path = config.APP_DATA_DIR / str(repo_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def deploy_env(conn: sqlite3.Connection, repo: sqlite3.Row) -> dict[str, str]:
    env = secret_env(conn, repo["id"])
    env["APP_DATA_DIR"] = str(data_dir(repo["id"]))
    return env


# --------------------------------------------------------------------------- #
# what the app says it needs
# --------------------------------------------------------------------------- #

def _config_needs(source: str) -> dict[str, str]:
    """`NEEDS` from app/config.py, read as a literal and never run: the file is
    the branch's, so it is parsed, and anything but a dict of strings is
    ignored rather than evaluated."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if not (isinstance(target, ast.Name) and target.id == "NEEDS"):
            continue
        try:
            found = ast.literal_eval(value) if value is not None else {}
        except (ValueError, SyntaxError):
            return {}
        if not isinstance(found, dict):
            return {}
        return {k: v for k, v in found.items()
                if isinstance(k, str) and isinstance(v, str)}
    return {}


_NEEDS_HEADING = re.compile(r"^#{1,4}\s*needs\s*$", re.I)
_NEEDS_LINE = re.compile(r"^[\s>*-]*`?([A-Z][A-Z0-9_]{1,63})`?\s*[:=—–-]\s*(.*)$")


def _plan_needs(plan: str) -> dict[str, str]:
    """The `## Needs` list of a plan: one `NAME: what it is` per line."""
    out: dict[str, str] = {}
    inside = False
    for line in plan.splitlines():
        if line.lstrip().startswith("#"):
            inside = bool(_NEEDS_HEADING.match(line.strip()))
            continue
        if inside:
            m = _NEEDS_LINE.match(line)
            if m:
                out[m.group(1)] = m.group(2).strip()
    return out


def needs(conn: sqlite3.Connection, repo: sqlite3.Row) -> list[dict[str, Any]]:
    """Every secret the app asks for, with whether it is set. From the code on
    the default branch, the code waiting in open pulls, and the newest plan.
    Names only reach the page, as field labels; nothing here reaches a shell."""
    found: dict[str, str] = {}
    git_dir = gitcmd.repo_path(repo["owner_name"], repo["name"])
    refs = [repo["default_branch"]] + [r["head_branch"] for r in conn.execute(
        "SELECT head_branch FROM pulls WHERE repo_id=? AND state='open' "
        "ORDER BY number DESC LIMIT 3", (repo["id"],))]
    for ref in refs:
        try:
            blob = gitcmd.read_blob(git_dir, ref, "app/config.py")
        except gitcmd.GitError:
            continue
        for name, what in _config_needs(blob.get("content") or "").items():
            found.setdefault(name, what)
    # The plan is only a forecast of what the code will read. Once the code
    # says, it is the answer: a plan that named the key differently would
    # otherwise ask forever for a key nothing reads.
    plan = None if found else conn.execute(
        """SELECT c.body FROM issue_comments c JOIN issues i ON i.id = c.issue_id
           WHERE i.repo_id=? AND c.author_kind='agent' AND c.body LIKE '## Spec%'
           ORDER BY c.id DESC LIMIT 1""", (repo["id"],)).fetchone()
    if plan is not None:
        for name, what in _plan_needs(plan["body"]).items():
            found.setdefault(name, what)
    have = set(secret_names(conn, repo["id"]))
    out = [{"name": n, "description": d[:200], "set": n in have}
           for n, d in sorted(found.items()) if env_name_error(n) is None]
    listed = {n["name"] for n in out}
    # A secret the owner set that the code no longer names still shows, so it
    # can be removed.
    out += [{"name": n, "description": "", "set": True, "unused": True}
            for n in sorted(have - listed)]
    return out


# --------------------------------------------------------------------------- #
# New app
# --------------------------------------------------------------------------- #

def ensure_agent(conn: sqlite3.Connection, actor: Actor, name: str, slug: str) -> int:
    """The owner's agent by this name, made on first use on the shipped role.
    Only ever called from New app, a human's act (rule 1)."""
    row = conn.execute("SELECT id FROM agents WHERE owner_id=? AND name=?",
                       (actor.user_id, name)).fetchone()
    if row is not None:
        return row["id"]
    role = conn.execute("SELECT id FROM agent_roles WHERE owner_id=? AND slug=?",
                        (actor.user_id, slug)).fetchone()
    if role is None:
        raise ValueError(f"the shipped {slug} role is missing — restart gatekeep to seed it")
    cur = conn.execute(
        """INSERT INTO agents (owner_id, name, description, role_id, status, created_at)
           VALUES (?,?,?,?, 'idle', ?)""",
        (actor.user_id, name, "Made by New app.", role["id"], now()))
    audit(conn, actor, "agent.create", None, name)
    return cur.lastrowid


def create(conn: sqlite3.Connection, actor: Actor, name: str, idea: str,
           is_private: bool) -> tuple[sqlite3.Row, sqlite3.Row | None, str]:
    """Make the repository, its agents, its card, and send the card to Plan.

    Returns (repo, run, note). A run of None means the card waits in Backlog
    and the note says why: the repository still exists, because creating it
    was the part the person asked for.
    """
    owner = conn.execute("SELECT * FROM users WHERE id=?", (actor.user_id,)).fetchone()
    # Before anything reaches the disk: a missing role is a refusal, and a
    # refusal must not leave a bare repository behind for the next try to trip on.
    planner = ensure_agent(conn, actor, *PLANNER)
    builder = ensure_agent(conn, actor, *BUILDER)
    big = ensure_agent(conn, actor, *BUILDER_LARGE)
    checker = ensure_agent(conn, actor, *CHECKER)
    git_dir = gitcmd.init_repo(owner["username"], name, "main")
    gitcmd.commit_files(git_dir, "main", template_files(name, idea),
                        owner["display_name"] or owner["username"],
                        owner["email"] or "local@gatekeep.local",
                        "Start from gatekeep's web app template")
    ts = now()
    description = idea.strip().splitlines()[0][:500] if idea.strip() else ""
    # auto_approve, not auto_mode: the safe list settles reading and testing,
    # and anything else a build asks still reaches the owner.
    cur = conn.execute(
        """INSERT INTO repos (owner_id, name, description, default_branch, is_private,
                              is_app, preview_cmd, verify_cmd, auto_approve,
                              created_at, updated_at)
           VALUES (?,?,?, 'main', ?, 1, ?, ?, 1, ?, ?)""",
        (actor.user_id, name, description, int(is_private), PREVIEW_CMD, VERIFY_CMD,
         ts, ts))
    repo_id = cur.lastrowid
    audit(conn, actor, "repo.create", repo_id, f"{name} (app)")

    board = pipeline.ensure_board(conn, repo_id)
    conn.execute(
        "UPDATE boards SET spec_agent_id=?, implement_agent_id=?, review_agent_id=NULL, "
        "implement_large_agent_id=?, endpoints_agent_id=? WHERE id=?",
        (planner, builder, big, checker, board["id"]))
    audit(conn, actor, "board.pipeline", repo_id,
          f"spec #{planner}, implement #{builder}, implement large #{big}, review off, "
          f"endpoints #{checker}")
    board = conn.execute("SELECT * FROM boards WHERE id=?", (board["id"],)).fetchone()

    repo = conn.execute(
        """SELECT r.*, u.username AS owner_name FROM repos r
           JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo_id,)).fetchone()
    title = (idea.strip().splitlines()[0] if idea.strip() else f"Build {name}")[:120]
    # The first issue asks for the basic version, not the idea entire: the
    # smallest page that shows it working is what gets deployed today, and
    # every later issue grows it.
    body = (f"{idea.strip()}\n\nBuild the first version of this as the app in "
            "this repository, following its CLAUDE.md: the basic page that shows "
            "the idea working, and nothing more. Later issues grow it.")
    issue, _ = retry_on_conflict(pipeline.file_issue)(conn, repo, actor, title, body,
                                                      on_board=True)
    card = conn.execute(
        "SELECT * FROM cards WHERE board_id=? AND issue_id=?",
        (board["id"], issue["id"])).fetchone()
    try:
        run = pipeline.dispatch_stage(conn, repo, board, card, "spec", actor)
    except ValueError as exc:
        return repo, None, str(exc)
    return repo, run, ""


# --------------------------------------------------------------------------- #
# Deploy
# --------------------------------------------------------------------------- #

def waiting_pull(conn: sqlite3.Connection, repo: sqlite3.Row) -> dict[str, Any] | None:
    """The newest open pull, with its check's verdict from the run behind it."""
    pull = conn.execute(
        "SELECT * FROM pulls WHERE repo_id=? AND state='open' ORDER BY number DESC LIMIT 1",
        (repo["id"],)).fetchone()
    if pull is None:
        return None
    card = pipeline.card_for_pull(conn, repo["id"], pull["number"])
    check = None
    if card is not None:
        run = pipeline.last_run(conn, card["id"], "implement")
        check = run["verify_status"] if run is not None else None
    return {"number": pull["number"], "title": pull["title"],
            "head_branch": pull["head_branch"], "check": check, "row": pull}


def deploy_refusal(conn: sqlite3.Connection, repo: sqlite3.Row) -> str | None:
    """Why Deploy cannot go ahead, or None. Checked before the PIN."""
    from . import deploy

    pull = waiting_pull(conn, repo)
    if pull is not None and pull["check"] != "passed":
        return (f"pull #{pull['number']} has not passed its check — "
                "open it to see why, or close it to deploy what is on main")
    return deploy.refusal(conn, repo)


def deploy_app(conn: sqlite3.Connection, repo: sqlite3.Row, actor: Actor) -> int | None:
    """Merge the waiting pull, then turn the deployment on. The caller has
    already refused and asked for the PIN. Returns the merged pull's number."""
    from . import deploy

    # The switch first: it only writes rows, so if it refuses, the rollback
    # undoes it whole. A merge moves a ref, which no rollback puts back.
    row = deploy.get(conn, repo["id"])
    if row is None or not row["enabled"]:
        deploy.enable(conn, repo, actor)
    pull = waiting_pull(conn, repo)
    if pull is None:
        return None
    row = pull["row"]
    text = (f"Merge pull request #{row['number']} from {row['head_branch']}\n\n"
            f"{row['title']}\n")
    pipeline.merge_pull_row(conn, repo, actor, row, "merge", text)
    return row["number"]
