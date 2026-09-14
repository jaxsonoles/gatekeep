"""Agent roles — what kind of work a run is, and what it is allowed to leave.

A role is the answer to a question gatekeep could not previously ask: *what is this
run for?* Without one, every run is "here is a card, go", which is why an agent
asked for a specification will happily implement the whole feature instead.

A role carries three separable things:

* **Instructions** — reaches the CLI as ``--append-system-prompt-file``. Always
  human-authored. It is never composed from card, issue or repository content,
  because content an agent can write must never become the next agent's system
  prompt.
* **Limits** — model, effort, tool policy, budget, timeout. These bound what a
  run costs before it starts.
* **A write scope** — the paths a run may leave behind. The CLI cannot confine a
  file tool to a directory, so gatekeep enforces this where it does have control:
  at ``git add``. That is the guarantee that actually holds. A spec agent that
  ignores every word of its instructions still cannot land a ``.py`` file.

The built-in library ships as markdown beside this module, in the same format
Claude Code uses for a subagent plus a few ``gatekeep-`` keys. Seeding is idempotent
and runs every boot, the same contract as ``db.MIGRATIONS``.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path, PurePosixPath
from typing import Any

from . import config
from .db import now

ROLE_DIR = Path(__file__).resolve().parent / "roles"

WRITE_SCOPES = ("none", "docs", "code")

# What `docs` means. Deliberately generous about prose and silent about
# everything else: a docs-scoped role that wants to touch source is a role that
# should have been given `code`.
DOCS_GLOBS = ("docs/**", "specs/**", "*.md", "*.markdown", "*.txt",
              "README*", "CHANGELOG*", "LICENSE*")

# Refused even under `code`. Secrets and local state have no business in a
# commit, and `.claude/**` is here for a sharper reason: a run that commits
# `.claude/settings.json` installs hooks that execute in the *next* run's
# worktree. A disposable directory is not a sandbox if it can be pre-loaded.
CODE_DENY = (".env", ".env.*", "**/.env", "**/.env.*",
             "*.pem", "*.key", "id_rsa*", "**/*.pem", "**/*.key",
             "*.db", "*.sqlite*", "**/*.db", "**/*.sqlite*",
             ".claude/**", "**/.claude/**",
             "node_modules/**", "**/node_modules/**",
             ".venv/**", "**/.venv/**", "**/__pycache__/**")

# Never granted to any shipped role. A subagent spawn multiplies spend invisibly
# and escapes the turn accounting, which makes it the single most expensive
# thing a cheap role can do by accident.
ALWAYS_DENIED = ("Task",)

_FIELDS = {
    "name": "name",
    "description": "description",
    "model": "model",
    "effort": "effort",
    "tools": "tools",
    "allowed-tools": "allowed_tools",
    "disallowed-tools": "disallowed_tools",
    "gatekeep-write-scope": "write_scope",
    "gatekeep-max-budget-usd": "max_budget_usd",
    "gatekeep-max-turns": "max_turns",
    "gatekeep-timeout": "timeout_seconds",
    "gatekeep-restricted": "restricted",
}
# Role files written under the old name still parse. Read-only: nothing here
# writes a role file back, so the old keys are accepted and never emitted.
_FIELDS.update({"gitit-" + k[len("gatekeep-"):]: v
                for k, v in tuple(_FIELDS.items()) if k.startswith("gatekeep-")})

_NUMERIC = {"max_budget_usd": float, "max_turns": int, "timeout_seconds": int}


def parse_role_file(text: str, slug: str) -> dict[str, Any]:
    """Parse one role markdown file into a row-shaped dict.

    Hand-parsed rather than via PyYAML: the frontmatter subset is `key: value`
    between `---` fences, and PyYAML is only transitively present here through
    uvicorn[standard]. Depending on a transitive import is how a working install
    breaks on an unrelated upgrade.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{slug}: no frontmatter")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError(f"{slug}: unterminated frontmatter") from None

    role: dict[str, Any] = {
        "slug": slug, "name": slug.title(), "description": "",
        "system_prompt": "\n".join(lines[end + 1:]).strip(),
        "model": "", "effort": "", "tools": "", "allowed_tools": "",
        "disallowed_tools": "", "max_budget_usd": 0.0, "max_turns": 0,
        "timeout_seconds": 0, "restricted": 0, "write_scope": "none",
    }
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        key, _, value = raw.partition(":")
        field = _FIELDS.get(key.strip())
        if field is None:
            continue                      # unknown keys are ignored, not fatal
        value = value.strip()
        if field in _NUMERIC:
            role[field] = _NUMERIC[field](value)
        elif field == "restricted":
            role[field] = 1 if value.lower() in ("true", "yes", "1") else 0
        else:
            role[field] = value

    if role["write_scope"] not in WRITE_SCOPES:
        raise ValueError(f"{slug}: unknown write scope {role['write_scope']!r}")
    if not role["system_prompt"]:
        raise ValueError(f"{slug}: no instructions — a role with none does nothing")
    return role


def render_role_file(role: dict[str, Any] | sqlite3.Row) -> str:
    """The role as the file `parse_role_file` reads: what Download hands you
    and what Import takes back. Empty and default values are left out so the
    file says only what the role set."""
    get = lambda k: _get(role, k)  # noqa: E731 - a Row has no .get
    lines = ["---", f"name: {get('name') or get('slug')}"]
    description = " ".join((get("description") or "").split())
    if description:
        lines.append(f"description: {description}")
    for key, field in (("model", "model"), ("effort", "effort"), ("tools", "tools"),
                       ("allowed-tools", "allowed_tools"),
                       ("disallowed-tools", "disallowed_tools")):
        if get(field):
            lines.append(f"{key}: {get(field)}")
    lines.append(f"gatekeep-write-scope: {get('write_scope') or 'none'}")
    if get("max_budget_usd"):
        lines.append(f"gatekeep-max-budget-usd: {get('max_budget_usd')}")
    if get("max_turns"):
        lines.append(f"gatekeep-max-turns: {get('max_turns')}")
    if get("timeout_seconds"):
        lines.append(f"gatekeep-timeout: {get('timeout_seconds')}")
    if get("restricted"):
        lines.append("gatekeep-restricted: true")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + (get("system_prompt") or "").strip() + "\n"


def split_tools(value: str) -> list[str]:
    """Split a tool list on commas only.

    Not on whitespace: a permission rule like `Bash(git diff:*)` contains a
    space, and each entry is passed to the CLI as its own argv element anyway.
    """
    return [t.strip() for t in value.split(",") if t.strip()]


def slugify(text: str) -> str:
    out = "".join(ch.lower() if ch.isalnum() else "-" for ch in text)
    while "--" in out:
        out = out.replace("--", "-")
    return out.strip("-")[:48] or "role"


def builtin_roles() -> list[dict[str, Any]]:
    roles = []
    for path in sorted(ROLE_DIR.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        role = parse_role_file(text, path.stem)
        role["builtin"] = 1
        role["source_sha"] = hashlib.sha256(text.encode()).hexdigest()[:16]
        roles.append(role)
    return roles


# Every column a role's definition owns. Shared with the router, which
# builds the same INSERT for an imported role.
COLUMNS = ("slug", "name", "description", "system_prompt", "model", "effort",
            "tools", "allowed_tools", "disallowed_tools", "max_budget_usd",
            "max_turns", "timeout_seconds", "restricted", "write_scope",
            "builtin", "source_sha")


def seed_roles(conn: sqlite3.Connection) -> int:
    """Install the shipped library for every user. Idempotent, runs every boot.

    A role whose `source_sha` is empty was edited by a human, and is left alone
    forever after — that one column is both "where did this come from" and "may
    I still update it", which is why editing clears it.
    """
    shipped = builtin_roles()
    users = [r["id"] for r in conn.execute("SELECT id FROM users")]
    touched = 0
    for user_id in users:
        for role in shipped:
            existing = conn.execute(
                "SELECT id, source_sha FROM agent_roles WHERE owner_id=? AND slug=?",
                (user_id, role["slug"])).fetchone()
            if existing is None:
                cols = ", ".join(("owner_id", *COLUMNS, "created_at", "updated_at"))
                marks = ", ".join("?" * (len(COLUMNS) + 3))
                conn.execute(
                    f"INSERT INTO agent_roles ({cols}) VALUES ({marks})",
                    (user_id, *(role[c] for c in COLUMNS), now(), now()))
                touched += 1
            elif existing["source_sha"] and existing["source_sha"] != role["source_sha"]:
                sets = ", ".join(f"{c}=?" for c in COLUMNS)
                conn.execute(
                    f"UPDATE agent_roles SET {sets}, updated_at=? WHERE id=?",
                    (*(role[c] for c in COLUMNS), now(), existing["id"]))
                touched += 1
    return touched


# Where a Claude Code subagent definition lives, by convention. Globbed with no
# user input anywhere in the path: an endpoint that accepts a path is a
# local-file-read primitive, and there is no version of that worth shipping.
IMPORT_DIR = Path.home() / ".claude" / "agents"


def importable() -> list[dict[str, Any]]:
    """Subagent files on this machine that could become roles."""
    found = []
    for path in sorted(IMPORT_DIR.glob("*.md")):
        try:
            role = parse_role_file(path.read_text(encoding="utf-8"), path.stem)
        except (ValueError, OSError) as exc:
            found.append({"slug": path.stem, "error": str(exc)})
            continue
        found.append({"slug": role["slug"], "name": role["name"],
                      "description": role["description"], "model": role["model"],
                      "tools": role["tools"]})
    return found


def close_role(role: dict[str, Any]) -> dict[str, Any]:
    """Shut a role that came from outside this library as far as it will go.

    Both doors in share the one fact that matters — somebody else wrote it. A
    standard subagent file has no `gatekeep-write-scope`, and inferring one from
    the tools it lists ("it asked for Write, so let it write source") would hand
    foreign text authority nobody granted it. `allowed_tools` is worse than
    that: it *grants* auto-approval, so carrying the author's copy across would
    let them decide what your runs never stop to ask about. So what arrives can
    commit nothing, pre-approves nothing, and has the damaging tools denied.
    Widening any of it is a separate, deliberate, human-only edit.
    """
    role["write_scope"] = "none"
    role["allowed_tools"] = ""
    role["builtin"] = 0
    role["source_sha"] = ""              # never re-seeded over
    if not role["disallowed_tools"]:
        role["disallowed_tools"] = "Bash, Task, Write, Edit, NotebookEdit"
    if not role["max_budget_usd"]:
        role["max_budget_usd"] = 1.0
    if not role["timeout_seconds"]:
        role["timeout_seconds"] = 600
    return role


def import_role(text: str, slug: str) -> dict[str, Any]:
    """Parse a foreign subagent file into a role, closed as far as it will go."""
    return close_role(parse_role_file(text, slug))


def free_slug(conn: sqlite3.Connection, owner_id: int, slug: str) -> str:
    """The given slug, or the first numbered variant this owner does not use.

    A copy taken from the catalog must not collide with a role of the same name
    already in the library — most often the built-in the author started from.
    """
    base = slugify(slug)[:44]
    candidate, n = base, 2
    while conn.execute("SELECT 1 FROM agent_roles WHERE owner_id=? AND slug=?",
                       (owner_id, candidate)).fetchone():
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def adopt(conn: sqlite3.Connection, owner_id: int, src: sqlite3.Row) -> int:
    """Copy a published role into another account's library. Returns the new id.

    The copy is a copy, not a link: the author can edit or delist theirs
    afterwards and yours is untouched. It lands closed — see `close_role` — and
    unpublished, because whether to share it on is the new owner's decision.
    """
    role = close_role({c: src[c] for c in COLUMNS})
    role["slug"] = free_slug(conn, owner_id, src["slug"])
    cols = ", ".join(("owner_id", *COLUMNS, "created_at", "updated_at"))
    marks = ", ".join("?" * (len(COLUMNS) + 3))
    cur = conn.execute(f"INSERT INTO agent_roles ({cols}) VALUES ({marks})",
                       (owner_id, *(role[c] for c in COLUMNS), now(), now()))
    return int(cur.lastrowid)


# --------------------------------------------------------------------------- #
# policy
# --------------------------------------------------------------------------- #

def resolve_policy(role: sqlite3.Row | None,
                   agent_model: str = "") -> dict[str, Any]:
    """Flatten a role into the policy a run is executed under.

    Snapshotted onto the run at dispatch, so changing a role later never
    rewrites what an old run was allowed to do.
    """
    if role is None:
        # No role: the pre-role behaviour, plus the denials that are not
        # negotiable. `code` because that is what unroled runs always did, and
        # silently narrowing them would break existing boards.
        return {
            "slug": "", "system_prompt": "", "model": agent_model, "effort": "",
            "tools": [], "allowed_tools": [], "disallowed_tools": list(ALWAYS_DENIED),
            "max_budget_usd": config.RUN_MAX_BUDGET_USD, "max_turns": 0,
            "timeout_seconds": config.RUN_TIMEOUT_SECONDS, "restricted": False,
            "write_scope": "code",
        }

    denied = split_tools(role["disallowed_tools"])
    for tool in ALWAYS_DENIED:
        if tool not in denied:
            denied.append(tool)
    return {
        "slug": role["slug"],
        "system_prompt": role["system_prompt"],
        # The account overrides its role: an agent pinned to a model is a
        # deliberate choice about that agent, not about the kind of work.
        "model": agent_model or role["model"],
        "effort": role["effort"],
        "tools": split_tools(role["tools"]),
        "allowed_tools": split_tools(role["allowed_tools"]),
        "disallowed_tools": denied,
        "max_budget_usd": role["max_budget_usd"] or config.RUN_MAX_BUDGET_USD,
        "max_turns": role["max_turns"],
        "timeout_seconds": role["timeout_seconds"] or config.RUN_TIMEOUT_SECONDS,
        "restricted": bool(role["restricted"]),
        "write_scope": role["write_scope"],
    }


def policy_for_run(run: sqlite3.Row) -> dict[str, Any]:
    """The policy a claimed run executes under, from its snapshot."""
    raw = ""
    try:
        raw = run["run_policy"] or ""
    except (IndexError, KeyError):
        pass
    if not raw:
        return resolve_policy(None, _get(run, "agent_model") or "")
    try:
        policy = json.loads(raw)
    except ValueError:
        return resolve_policy(None, _get(run, "agent_model") or "")
    return policy if isinstance(policy, dict) else resolve_policy(None)


def _get(row: sqlite3.Row, key: str) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError):
        return None


def partition_paths(paths: list[str],
                    write_scope: str) -> tuple[list[str], list[str]]:
    """Split changed paths into (may be committed, must be discarded).

    This is the enforcement the system prompt only asks for politely.
    """
    if write_scope == "none":
        return [], list(paths)

    keep, drop = [], []
    for path in paths:
        p = PurePosixPath(path)
        if any(p.full_match(glob) for glob in CODE_DENY):
            drop.append(path)
        elif write_scope == "code":
            keep.append(path)
        elif any(p.full_match(glob) for glob in DOCS_GLOBS):
            keep.append(path)
        else:
            drop.append(path)
    return keep, drop
