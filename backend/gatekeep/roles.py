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
import re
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

# --------------------------------------------------------------------------- #
# the claude -p options a role may set
# --------------------------------------------------------------------------- #

# Every level the CLI takes. `ultracode` orchestrates subagents, so it is only
# accepted from a role that allows them.
EFFORTS = ("", "low", "medium", "high", "xhigh", "max", "ultracode")

# Only the modes that are no wider than acceptEdits (hard rule 7). `auto` is
# left out on purpose: its classifier approves what acceptEdits would have sent
# to a person through the relay, and bypassPermissions skips the relay outright.
PERMISSION_MODES = ("", "acceptEdits", "default", "dontAsk", "plan")
# Narrowest first. The worker runs the narrower of the role's mode and the
# server's, so a role can tighten GATEKEEP_PERMISSION_MODE and never loosen it.
MODE_ORDER = ("plan", "dontAsk", "default", "acceptEdits")

PROMPT_MODES = ("append", "replace")
PERMISSION_PROMPTS = ("", "none")

# A model alias or id. Single token: these reach argv, never a shell, but a
# value that is plainly not a model name is a typo worth refusing at save.
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/\[\]-]{0,95}$")
_AUTOCOMPACT_RE = re.compile(r"^(auto|\d+(\.\d+)?[kKmM]?)$")
_AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# JSON and prompt text ride argv, where one argument tops out near 128 KiB.
# Well under that, so the kernel never refuses the exec.
TEXT_LIMIT = 20000

# field -> kind. The kinds are checked by `check_option`; the router, the role
# file parser and the agent overrides all go through it.
OPTIONS: dict[str, str] = {
    "model": "model",
    "effort": "effort",
    "fallback_model": "models",
    "advisor": "model",
    "autocompact": "autocompact",
    "system_prompt": "prompt",
    "prompt_mode": "prompt_mode",
    "exclude_dynamic_prompt": "bool",
    "tools": "tools",
    "allowed_tools": "tools",
    "disallowed_tools": "tools",
    "permission_mode": "permission_mode",
    "permission_prompts": "permission_prompts",
    "restricted": "bool",
    "allow_subagents": "bool",
    "subagents": "subagents",
    "subagent_prompt": "text",
    "forward_subagent_text": "bool",
    "max_budget_usd": "budget",
    "max_turns": "turns",
    "timeout_seconds": "timeout",
    "json_schema": "json_schema",
    "include_hook_events": "bool",
    "no_session_persistence": "bool",
}

# What an agent may set differently from its role: every CLI option except the
# model, which has had its own column on the agent since before roles existed.
# The write scope is not here because it is not a CLI option — it is gatekeep's
# own rule about what the kind of work may leave, and that belongs to the role.
OVERRIDABLE = tuple(k for k in OPTIONS if k != "model")

# What survives adopting somebody else's agent. Everything else falls back to
# the role, which arrives closed (`close_role`): an override is how an agent
# widens its role, so a stranger's overrides are exactly what must not travel.
ADOPTABLE_OVERRIDES = ("effort", "fallback_model", "advisor", "autocompact",
                       "exclude_dynamic_prompt", "json_schema",
                       "include_hook_events", "no_session_persistence")


def _model(value: str) -> str:
    value = value.strip()
    if value and not _MODEL_RE.match(value):
        raise ValueError(f"{value!r} is not a model name")
    return value


def check_option(field: str, value: Any) -> Any:
    """One option's value, normalised to what its column stores.

    Raises ValueError with a sentence a person can act on.
    """
    kind = OPTIONS.get(field)
    if kind is None:
        raise ValueError(f"{field} is not an option gatekeep sets")
    if kind == "bool":
        if isinstance(value, str):
            return 1 if value.strip().lower() in ("true", "yes", "1", "on") else 0
        return 1 if value else 0
    if kind in ("budget", "turns", "timeout"):
        try:
            num = float(value) if kind == "budget" else int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{field} must be a number") from None
        top = {"budget": 1000, "turns": 1000, "timeout": 86400}[kind]
        if num < 0 or num > top:
            raise ValueError(f"{field} must be between 0 and {top}")
        return num

    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    if kind == "model":
        return _model(value)
    if kind == "models":
        chain = [_model(m) for m in value.split(",") if m.strip()]
        if len(chain) > 5:
            raise ValueError("fallback_model takes at most five models")
        return ",".join(chain)
    if kind == "autocompact":
        value = value.strip()
        if value and not _AUTOCOMPACT_RE.match(value):
            raise ValueError("autocompact is 'auto' or a token count such as 500k")
        return value
    if kind == "effort":
        if value not in EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(e or 'default' for e in EFFORTS)}")
        return value
    if kind == "prompt_mode":
        if value not in PROMPT_MODES:
            raise ValueError("prompt_mode must be append or replace")
        return value
    if kind == "permission_mode":
        if value not in PERMISSION_MODES:
            raise ValueError(
                "permission_mode must be one of acceptEdits, default, dontAsk, plan "
                "— nothing wider than acceptEdits is offered")
        return value
    if kind == "permission_prompts":
        if value not in PERMISSION_PROMPTS:
            raise ValueError("permission_prompts is empty (the relay asks you) or none")
        return value
    if kind == "tools":
        if len(value) > 1000:
            raise ValueError(f"{field} is too long")
        return value
    if kind == "prompt":
        if len(value) > 40000:
            raise ValueError("the instructions are too long")
        return value
    if kind == "text":
        if len(value) > TEXT_LIMIT:
            raise ValueError(f"{field} is longer than {TEXT_LIMIT} characters")
        return value
    if kind in ("json_schema", "subagents"):
        if not value.strip():
            return ""
        if len(value) > TEXT_LIMIT:
            raise ValueError(f"{field} is longer than {TEXT_LIMIT} characters")
        try:
            data = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"{field} is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise ValueError(f"{field} must be a JSON object")
        if kind == "subagents":
            for name, spec in data.items():
                if not _AGENT_NAME_RE.match(name):
                    raise ValueError(f"subagent name {name!r} must be letters, digits, - or _")
                if not isinstance(spec, dict) or not all(
                        isinstance(spec.get(k), str) and spec[k].strip()
                        for k in ("description", "prompt")):
                    raise ValueError(f"subagent {name!r} needs a description and a prompt")
        # Compact, so what is stored is exactly the argv element the CLI gets.
        return json.dumps(data, separators=(",", ":"))
    raise AssertionError(kind)


def combination_error(role: dict[str, Any] | sqlite3.Row) -> str:
    """Why these options cannot go together, or '' when they can.

    Checked against the whole role after an edit, because each of these is two
    fields and a PATCH may carry only one of them.
    """
    get = lambda k: _get(role, k)  # noqa: E731 - a Row has no .get
    if not get("allow_subagents"):
        if get("effort") == "ultracode":
            return "ultracode effort runs subagents — allow subagents first"
        if get("subagents"):
            return "subagent definitions do nothing until subagents are allowed"
    return ""

# The newer option columns and their empty values, in the order the role file
# writes them. Shared by the parser, the file renderer and `resolve_policy`.
ROLE_DEFAULTS: dict[str, Any] = {
    "fallback_model": "", "advisor": "", "autocompact": "",
    "prompt_mode": "append", "exclude_dynamic_prompt": 0,
    "permission_mode": "", "permission_prompts": "",
    "allow_subagents": 0, "subagents": "", "subagent_prompt": "",
    "forward_subagent_text": 0, "json_schema": "",
    "include_hook_events": 0, "no_session_persistence": 0,
}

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
    "gatekeep-fallback-model": "fallback_model",
    "gatekeep-advisor": "advisor",
    "gatekeep-autocompact": "autocompact",
    "gatekeep-prompt-mode": "prompt_mode",
    "gatekeep-exclude-dynamic-prompt": "exclude_dynamic_prompt",
    "gatekeep-permission-mode": "permission_mode",
    "gatekeep-permission-prompts": "permission_prompts",
    "gatekeep-allow-subagents": "allow_subagents",
    "gatekeep-subagents": "subagents",
    "gatekeep-subagent-prompt": "subagent_prompt",
    "gatekeep-forward-subagent-text": "forward_subagent_text",
    "gatekeep-json-schema": "json_schema",
    "gatekeep-include-hook-events": "include_hook_events",
    "gatekeep-no-session-persistence": "no_session_persistence",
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
        **ROLE_DEFAULTS,
    }
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        key, _, value = raw.partition(":")
        field = _FIELDS.get(key.strip())
        if field is None:
            continue                      # unknown keys are ignored, not fatal
        value = value.strip()
        if value.startswith('"'):
            # A value that needs more than one line is written as a JSON
            # string, which is the only quoting this format has.
            try:
                value = json.loads(value)
            except ValueError:
                raise ValueError(f"{slug}: {key.strip()} is not a valid quoted string") from None
        if field in _NUMERIC:
            role[field] = _NUMERIC[field](value)
        elif field in OPTIONS:
            try:
                role[field] = check_option(field, value)
            except ValueError as exc:
                raise ValueError(f"{slug}: {exc}") from None
        else:
            role[field] = value

    if role["write_scope"] not in WRITE_SCOPES:
        raise ValueError(f"{slug}: unknown write scope {role['write_scope']!r}")
    if not role["system_prompt"]:
        raise ValueError(f"{slug}: no instructions — a role with none does nothing")
    problem = combination_error(role)
    if problem:
        raise ValueError(f"{slug}: {problem}")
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
    for key, field in _FIELDS.items():
        if not key.startswith("gatekeep-") or field not in ROLE_DEFAULTS:
            continue
        value = get(field)
        if value in (None, "", 0) or value == ROLE_DEFAULTS[field]:
            continue
        if OPTIONS.get(field) == "bool":
            value = "true"
        elif "\n" in str(value) or str(value).startswith('"'):
            value = json.dumps(value)
        lines.append(f"{key}: {value}")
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
            *ROLE_DEFAULTS, "builtin", "source_sha")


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
    # Subagents are the other grant: a spawn escapes the turn count and runs
    # under a prompt the importer never read. Replacing the system prompt drops
    # Claude Code's own guidance about tools, which is not the author's to drop.
    role["allow_subagents"] = 0
    role["subagents"] = ""
    role["subagent_prompt"] = ""
    role["forward_subagent_text"] = 0
    role["prompt_mode"] = "append"
    if role.get("effort") == "ultracode":
        role["effort"] = ""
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

def check_overrides(raw: Any) -> dict[str, Any]:
    """An agent's overrides, validated and normalised. Raises ValueError."""
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("options must be an object")
    out = {}
    for key, value in raw.items():
        if key not in OVERRIDABLE:
            raise ValueError(f"{key} is not something an agent can override")
        out[key] = check_option(key, value)
    return out


def load_overrides(text: str | None) -> dict[str, Any]:
    """The stored overrides column, tolerating a row written by hand."""
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in OVERRIDABLE}


def close_overrides(options: dict[str, Any]) -> dict[str, Any]:
    """What of a stranger's agent overrides survives adopting it."""
    kept = {k: v for k, v in options.items() if k in ADOPTABLE_OVERRIDES}
    if kept.get("effort") == "ultracode":
        del kept["effort"]
    return kept


def resolve_policy(role: sqlite3.Row | None, agent_model: str = "",
                   overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Flatten a role, and the agent's overrides of it, into the policy a run
    is executed under.

    Snapshotted onto the run at dispatch, so changing a role later never
    rewrites what an old run was allowed to do.
    """
    if role is None:
        # No role: the pre-role behaviour, plus the denials that are not
        # negotiable. `code` because that is what unroled runs always did, and
        # silently narrowing them would break existing boards.
        raw: dict[str, Any] = {
            "slug": "", "system_prompt": "", "model": "", "effort": "",
            "tools": "", "allowed_tools": "", "disallowed_tools": "",
            "max_budget_usd": 0, "max_turns": 0, "timeout_seconds": 0,
            "restricted": 0, "write_scope": "code", **ROLE_DEFAULTS,
        }
    else:
        raw = {k: _get(role, k) for k in ("slug", "system_prompt", "model", "effort",
                                            "tools", "allowed_tools", "disallowed_tools",
                                            "max_budget_usd", "max_turns",
                                            "timeout_seconds", "restricted",
                                            "write_scope")}
        # A row from before these columns existed reads None: the default.
        raw.update({k: d if _get(role, k) is None else _get(role, k)
                    for k, d in ROLE_DEFAULTS.items()})
    raw.update(overrides or {})
    # The account overrides its role: an agent pinned to a model is a
    # deliberate choice about that agent, not about the kind of work.
    if agent_model:
        raw["model"] = agent_model

    subagents = bool(raw["allow_subagents"])
    denied = split_tools(raw["disallowed_tools"] or "")
    for tool in ALWAYS_DENIED:
        if subagents:
            # The switch means what it says: a Task left in the deny list by
            # the role it was flipped on would make it do nothing.
            denied = [t for t in denied if t != tool]
        elif tool not in denied:
            denied.append(tool)
    effort = raw["effort"] or ""
    if effort == "ultracode" and not subagents:
        effort = "xhigh"          # the orchestration half needs the Task tool
    return {
        "slug": raw["slug"] or "",
        "system_prompt": raw["system_prompt"] or "",
        "prompt_mode": raw["prompt_mode"] or "append",
        "exclude_dynamic_prompt": bool(raw["exclude_dynamic_prompt"]),
        "model": raw["model"] or "",
        "fallback_model": raw["fallback_model"] or "",
        "advisor": raw["advisor"] or "",
        "effort": effort,
        "autocompact": raw["autocompact"] or "",
        "tools": split_tools(raw["tools"] or ""),
        "allowed_tools": split_tools(raw["allowed_tools"] or ""),
        "disallowed_tools": denied,
        "permission_mode": raw["permission_mode"] or "",
        "permission_prompts": raw["permission_prompts"] or "",
        "allow_subagents": subagents,
        "subagents": raw["subagents"] if subagents else "",
        "subagent_prompt": raw["subagent_prompt"] if subagents else "",
        "forward_subagent_text": subagents and bool(raw["forward_subagent_text"]),
        "max_budget_usd": raw["max_budget_usd"] or config.RUN_MAX_BUDGET_USD,
        "max_turns": raw["max_turns"] or 0,
        "timeout_seconds": raw["timeout_seconds"] or config.RUN_TIMEOUT_SECONDS,
        "restricted": bool(raw["restricted"]),
        "write_scope": raw["write_scope"],
        "json_schema": raw["json_schema"] or "",
        "include_hook_events": bool(raw["include_hook_events"]),
        "no_session_persistence": bool(raw["no_session_persistence"]),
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
