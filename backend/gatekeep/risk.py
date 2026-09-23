"""Risk: how much a change could break, judged from what it touches.

Pure, like `autoapprove`: a list of changed paths in, a level out, no
database. The level is not readiness. Readiness asks whether the evidence is
in and green (`pipeline.readiness`); risk asks how much a wrong answer would
cost. The gate needs both and keeps them apart.

The policy is `.gatekeep/risk.toml`, read from the base branch and never
from the head under review, because the branch under review can edit it. A
repository's file can add globs to `low` and `high` and set the size cap;
it can never remove a default `high`. When there is no file the builtin
policy applies, and it is narrow on purpose: `low` is prose, and only when
every path in the diff is prose and the diff is small.
"""
from __future__ import annotations

import tomllib
from pathlib import PurePosixPath
from typing import Any, NamedTuple

from . import gitcmd

POLICY_FILE = ".gatekeep/risk.toml"
BUILTIN_VERSION = "builtin-1"
LEVELS = ("low", "medium", "high", "unclassified")

# Always high: the rules an agent runs under, the files that decide what
# runs, secrets, auth, data shape, dependencies, and anything executable.
DEFAULT_HIGH = (
    "CLAUDE.md", "**/CLAUDE.md", "AGENTS.md", "**/AGENTS.md",
    ".claude/**", ".gatekeep/**", ".github/**",
    ".env", ".env.*", "**/.env", "**/.env.*",
    "**/secrets*", "secrets*", "**/auth*", "auth*",
    "**/migrations/**", "migrations/**", "**/schema*", "schema*",
    "db.py", "**/db.py",
    "*.lock", "**/*.lock", "package-lock.json", "**/package-lock.json",
    "package.json", "**/package.json", "pyproject.toml", "**/pyproject.toml",
    "requirements*", "**/requirements*",
    "Dockerfile*", "**/Dockerfile*", "deploy/**", "dev.sh",
)
DEFAULT_LOW = ("*.md", "**/*.md", "docs/**", "*.txt", "**/*.txt")
# Lines changed, additions plus deletions, above which nothing is low.
DEFAULT_SIZE_CAP = 200
MAX_GLOBS = 100


class Policy(NamedTuple):
    high: tuple[str, ...]
    low: tuple[str, ...]
    size_cap: int
    version: str
    # A file that could not be read: everything under it is unclassified.
    error: str = ""
    # What the merge gate may land by itself: every path in the diff has to
    # match. The low globs unless the file says otherwise, and a file's list
    # replaces rather than adds, because narrowing it is the point.
    auto_merge: tuple[str, ...] = DEFAULT_LOW


class Decision(NamedTuple):
    level: str
    reasons: list[str]
    policy_version: str


BUILTIN = Policy(DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_SIZE_CAP, BUILTIN_VERSION)


def _globs(section: Any, name: str) -> tuple[str, ...]:
    if section is None:
        return ()
    if not isinstance(section, dict):
        raise ValueError(f"[{name}] must be a table")
    globs = section.get("globs", [])
    if not isinstance(globs, list) or not all(isinstance(g, str) and g.strip()
                                              for g in globs):
        raise ValueError(f"[{name}] globs must be a list of patterns")
    if len(globs) > MAX_GLOBS:
        raise ValueError(f"[{name}] has more than {MAX_GLOBS} globs")
    return tuple(g.strip() for g in globs)


def parse_policy(text: str, version: str) -> Policy:
    """A repository's additions to the builtin policy. Raises ValueError."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"not valid TOML: {exc}") from None
    high = _globs(data.get("high"), "high")
    low_section = data.get("low")
    low = _globs(low_section, "low")
    size_cap = DEFAULT_SIZE_CAP
    if isinstance(low_section, dict) and "size_cap" in low_section:
        cap = low_section["size_cap"]
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
            raise ValueError("[low] size_cap must be a whole number of lines")
        size_cap = cap
    auto = _globs(data.get("auto_merge"), "auto_merge")
    # Additions only. A default high stays high whatever the file says, and
    # a glob that is both is high.
    return Policy(DEFAULT_HIGH + high, DEFAULT_LOW + low, size_cap, version,
                  auto_merge=auto or DEFAULT_LOW + low)


def load_policy(git_dir, base_ref: str) -> Policy:
    """The policy as it is on the base. The builtin one when the file is
    absent; one whose `error` is set, and which classifies everything as
    unclassified, when the file is there and cannot be read."""
    try:
        raw = gitcmd.raw_blob(git_dir, base_ref, POLICY_FILE)
    except gitcmd.GitError:
        return BUILTIN
    try:
        version = gitcmd.run(git_dir, "rev-parse", f"{base_ref}:{POLICY_FILE}").strip()
    except gitcmd.GitError:
        version = "unknown"
    try:
        return parse_policy(raw.decode("utf-8"), version)
    except (ValueError, UnicodeDecodeError) as exc:
        return Policy(DEFAULT_HIGH, DEFAULT_LOW, DEFAULT_SIZE_CAP, version,
                      error=f"{POLICY_FILE} on the base could not be used: {exc}")


def _matches(path: str, globs: tuple[str, ...]) -> bool:
    p = PurePosixPath(path)
    return any(p.full_match(g) for g in globs)


def classify(changes: list[dict[str, Any]], policy: Policy = BUILTIN) -> Decision:
    """One level for a diff, with the reasons a person reads.

    Anything the classifier cannot see through is unclassified, never low:
    an empty diff, a binary, a policy that could not be read. One high path
    makes the change high. Low needs every path low and the whole diff
    under the cap. Everything else is medium.
    """
    if policy.error:
        return Decision("unclassified", [policy.error], policy.version)
    if not changes:
        return Decision("unclassified", ["the diff is empty"], policy.version)
    reasons: list[str] = []
    high = False
    for c in changes:
        for path in (c["path"], c.get("old_path")):
            if path and _matches(path, policy.high):
                reasons.append(f"{path} is high risk by policy")
                high = True
        if c.get("new_mode") == "100755" and c.get("old_mode") != "100755":
            reasons.append(f"{c['path']} is executable")
            high = True
        if c.get("new_mode") in ("120000", "160000"):
            reasons.append(f"{c['path']} is a link or a submodule")
            high = True
    if high:
        return Decision("high", reasons[:8], policy.version)
    binaries = [c["path"] for c in changes if c.get("binary")]
    if binaries:
        return Decision("unclassified",
                        [f"{p} is binary" for p in binaries[:5]], policy.version)
    lines = sum(c.get("additions", 0) + c.get("deletions", 0) for c in changes)
    if all(_matches(c["path"], policy.low) for c in changes):
        if lines <= policy.size_cap:
            return Decision("low", [f"{len(changes)} prose file(s), {lines} lines"],
                            policy.version)
        return Decision("medium", [f"prose only, but {lines} lines is over the "
                                   f"{policy.size_cap}-line cap"], policy.version)
    others = [c["path"] for c in changes if not _matches(c["path"], policy.low)]
    return Decision("medium", [f"{p} is code" for p in others[:5]], policy.version)


# --------------------------------------------------------------------------- #
# decisions bound to a SHA
# --------------------------------------------------------------------------- #

def lookup(conn, pull_id: int, head_sha: str):
    """The decision already made for this pull at this head, or None. A new
    commit simply has no row; nothing invalidates, because nothing was ever
    valid for another SHA."""
    if not head_sha:
        return None
    return conn.execute(
        """SELECT * FROM risk_decisions WHERE pull_id=? AND head_sha=?
           ORDER BY id DESC LIMIT 1""", (pull_id, head_sha)).fetchone()


def decide(conn, repo, pull, git_dir=None):
    """The risk decision for the pull's tip as it is now: the existing row
    for (pull, head) or a fresh one. Returns the row, or None when the refs
    cannot be resolved."""
    import json

    from .db import now

    git_dir = git_dir or gitcmd.repo_path(repo["owner_name"], repo["name"])
    try:
        head = gitcmd.resolve(git_dir, pull["head_branch"])
        base = gitcmd.resolve(git_dir, pull["base_branch"])
    except gitcmd.GitError:
        return None
    found = lookup(conn, pull["id"], head)
    if found is not None:
        return found
    policy = load_policy(git_dir, base)
    try:
        changed = gitcmd.changes(git_dir, base, head)
    except gitcmd.GitError as exc:
        decision = Decision("unclassified", [f"the diff could not be read: {exc}"],
                            policy.version)
    else:
        decision = classify(changed, policy)
    cur = conn.execute(
        """INSERT INTO risk_decisions (repo_id, pull_id, head_sha, base_sha, level,
                                       policy_version, reasons, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (repo["id"], pull["id"], head, base, decision.level, decision.policy_version,
         json.dumps(decision.reasons), now()))
    return conn.execute("SELECT * FROM risk_decisions WHERE id=?",
                        (cur.lastrowid,)).fetchone()


def to_json(row) -> dict[str, Any] | None:
    import json

    if row is None:
        return None
    return {"id": row["id"], "level": row["level"], "head_sha": row["head_sha"],
            "base_sha": row["base_sha"], "policy_version": row["policy_version"],
            "reasons": json.loads(row["reasons"] or "[]"), "created_at": row["created_at"]}
