"""Whether a tool call a run makes is safe to answer without a person.

The relay (`routers/relay.py`) is the one that acts on this; this module only
decides. It never says "deny" — a call it doesn't recognise is still a
question for someone, exactly as if auto-approval were off. Pure and DB-free,
so it is testable on its own, the way `roles.split_tools` is.
"""
from __future__ import annotations

import shlex
from typing import Any

# Calls that only read the worktree the run already has.
SAFE_TOOLS = frozenset({"Read", "Glob", "Grep", "NotebookRead", "TodoWrite"})

# A shell command is safe when its program is here. An empty tuple means any
# arguments are fine — the program itself cannot write. A non-empty tuple is
# the allowed first argument (the subcommand); anything else about that call
# asks, because past that point the program can write.
SAFE_COMMANDS: dict[str, tuple[str, ...]] = {
    "ls": (), "cat": (), "head": (), "tail": (), "wc": (), "file": (),
    "stat": (), "rg": (), "grep": (), "pwd": (), "echo": (), "which": (),
    "pytest": (),
    "git": ("status", "diff", "log", "show", "rev-parse", "ls-files"),
    "npm": ("test", "run"),
}

# find can write and even execute with -exec/-delete/-ok — allowed only
# without those.
_FIND_UNSAFE_FLAGS = {"-exec", "-execdir", "-delete", "-ok", "-okdir", "-fprintf"}

# git branch is read-only bare (it lists); any argument turns it into a
# create, delete, move or rename, so only the bare form is safe.
_VERSION_FLAGS = {"--version", "-v", "-V"}

# Any of these hides a second command inside the first — the allowlist is
# for one simple command, never a pipeline or a substitution.
BLOCKING_CHARS = (";", "&", "|", "`", "$(", ">", "<", "\n")


def _tokens(command: str) -> list[str] | None:
    try:
        return shlex.split(command)
    except ValueError:
        return None


def _escapes_worktree(token: str) -> bool:
    return token.startswith("/") or token.startswith("~") or ".." in token


def _bash_allowed(command: str) -> bool:
    if any(ch in command for ch in BLOCKING_CHARS):
        return False
    tokens = _tokens(command)
    if not tokens:
        return False
    program, args = tokens[0], tokens[1:]
    if any(_escapes_worktree(t) for t in args):
        return False
    if program in ("python", "python3"):
        return args[:2] == ["-m", "pytest"]
    if program == "node":
        return bool(args) and args[0] in _VERSION_FLAGS
    if program == "find":
        return not (_FIND_UNSAFE_FLAGS & set(args))
    if program == "git" and args[:1] == ["branch"]:
        return len(args) == 1
    if program not in SAFE_COMMANDS:
        return False
    allowed = SAFE_COMMANDS[program]
    if not allowed:
        return True
    return bool(args) and args[0] in allowed


def classify(tool_name: str, tool_input: Any) -> str:
    """"allow" or "ask" — never "deny"."""
    if not isinstance(tool_input, dict):
        return "ask"
    if tool_name in SAFE_TOOLS:
        return "allow"
    if tool_name != "Bash":
        return "ask"
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return "ask"
    return "allow" if _bash_allowed(command) else "ask"
