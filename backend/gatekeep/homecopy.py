"""A run's working copy in its account's own home.

When a run belongs to an account other than the one gatekeep runs as, the agent
cannot work in gatekeep's worktree: that account cannot reach gatekeep's data
directory, and must not be able to. So the work moves, and only data crosses:

    gatekeep worktree --bundle--> ~account/.cache/gatekeep/run-N   (built as the account)
                                   agent works here, as the account
    gatekeep worktree <--patch--- ~account/.cache/gatekeep/run-N   (exported as the account)

gatekeep never runs git inside a directory the account controls. A checkout the
agent could write is a checkout whose `.git` it could replace — with hooks, with
an fsmonitor, with a gitdir pointing into someone else's repository — and every
one of those runs as gatekeep the moment gatekeep touches it. A bundle going in and a
patch coming out are inert; `git apply` writes them into gatekeep's own worktree,
where the write scope and the commit happen exactly as they do for any run.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import hostaccount
from .hostaccount import HostAccount

MAX_PATCH_BYTES = 256 * 1024 * 1024


class CopyError(Exception):
    pass


def path(account: HostAccount, name: str) -> str:
    return str(account.cache / name)


def _op(account: HostAccount, op: str, *args: str, input: bytes | None = None,
        timeout: float = 600) -> subprocess.CompletedProcess:
    try:
        proc = hostaccount.run_op(account, op, *args, input=input, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CopyError(f"{op} as {account.name} did not finish in {int(timeout)}s")
    except OSError as exc:
        raise CopyError(f"could not act as {account.name}: {exc}")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[-800:]
        raise CopyError(f"{op} as {account.name} failed (exit {proc.returncode})"
                        + (f": {err}" if err else ""))
    return proc


def prepare(account: HostAccount, git_dir: Path, ref: str, sha: str, name: str,
            branch: str = "") -> str:
    """Build the account's checkout of `sha`, on `branch` or detached."""
    bundle = subprocess.run(
        ["git", "--git-dir", str(git_dir), "bundle", "create", "-", ref],
        capture_output=True, check=False)
    if bundle.returncode != 0:
        raise CopyError("could not bundle the repository: "
                        + bundle.stderr.decode("utf-8", "replace").strip()[:400])
    dest = path(account, name)
    _op(account, "prepare", dest, ref, sha, branch, input=bundle.stdout)
    return dest


def empty(account: HostAccount, name: str) -> str:
    dest = path(account, name)
    _op(account, "mkdir", dest, timeout=60)
    return dest


def write(account: HostAccount, name: str, text: str) -> Path:
    _op(account, "write", path(account, name), input=text.encode("utf-8"), timeout=60)
    return Path(path(account, name))


def bring_back(account: HostAccount, name: str, base_sha: str, worktree: Path) -> int:
    """Apply what the account's copy changed onto gatekeep's worktree.

    Returns the patch size, 0 when nothing changed. Applied to the working tree
    only, never the index, so `worker.commit_worktree` sees it exactly as it
    would have seen an agent's edits made in place — write scope included.
    """
    proc = _op(account, "export", path(account, name), base_sha)
    patch = proc.stdout
    if len(patch) > MAX_PATCH_BYTES:
        raise CopyError(f"the run changed more than {MAX_PATCH_BYTES // 2**20} MB")
    if not patch.strip():
        return 0
    applied = subprocess.run(
        ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
        cwd=str(worktree), input=patch, capture_output=True, check=False)
    if applied.returncode != 0:
        raise CopyError("could not bring the run's changes back: "
                        + applied.stderr.decode("utf-8", "replace").strip()[:800])
    return len(patch)


def cleanup(account: HostAccount, *names: str) -> None:
    """Best effort, and as the account: only it can remove what it wrote."""
    try:
        hostaccount.run_op(account, "cleanup", *(path(account, n) for n in names),
                           timeout=120)
    except (OSError, subprocess.SubprocessError):
        pass
