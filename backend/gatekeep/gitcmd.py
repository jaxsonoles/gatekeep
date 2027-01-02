"""Thin, explicit wrapper around the git CLI operating on bare repositories.

Everything here speaks in plain dicts so the router layer stays dumb. We shell
out to real git rather than reimplementing it: the on-disk repos are ordinary
bare repos you can clone, fsck, or `git gc` by hand.
"""
from __future__ import annotations

import mimetypes
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import config

# Field/record separators that will never occur in git metadata.
FS = "\x1f"
RS = "\x1e"

_LOG_FMT = FS.join(["%H", "%h", "%an", "%ae", "%aI", "%cn", "%cI", "%s", "%b"]) + RS

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,255}$")


class GitError(RuntimeError):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def repo_path(owner: str, name: str) -> Path:
    if not NAME_RE.match(owner) or not NAME_RE.match(name):
        raise GitError("invalid repository path")
    return config.REPOS_DIR / owner / f"{name}.git"


def run(
    git_dir: Path,
    *args: str,
    stdin: bytes | None = None,
    text: bool = True,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> Any:
    cmd = ["git", "--git-dir", str(git_dir), *args]
    proc = subprocess.run(cmd, input=stdin, capture_output=True, check=False,
                          env={**os.environ, **env} if env else None)
    if check and proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip() or "git failed"
        raise GitError(msg, proc.returncode)
    return proc.stdout.decode("utf-8", "replace") if text else proc.stdout


# --------------------------------------------------------------------------- #
# creation
# --------------------------------------------------------------------------- #

def init_repo(owner: str, name: str, default_branch: str = "main") -> Path:
    path = repo_path(owner, name)
    if path.exists():
        raise GitError("repository already exists on disk")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "--bare", f"--initial-branch={default_branch}", str(path)],
        capture_output=True,
        check=True,
    )
    run(path, "config", "http.receivepack", "true")
    run(path, "config", "gatekeep.managed", "true")
    return path


def seed_initial_commit(
    git_dir: Path, branch: str, files: dict[str, str], author: str, email: str
) -> str:
    """Create a root commit with `files` using plumbing only — no worktree."""
    entries = []
    for rel, content in files.items():
        blob = run(git_dir, "hash-object", "-w", "--stdin",
                   stdin=content.encode()).strip()
        entries.append(f"100644 blob {blob}\t{rel}")
    tree = run(git_dir, "mktree", stdin=("\n".join(entries) + "\n").encode()).strip()
    env_args = [
        "-c", f"user.name={author}",
        "-c", f"user.email={email}",
    ]
    proc = subprocess.run(
        ["git", *env_args, "--git-dir", str(git_dir),
         "commit-tree", tree, "-m", "Initial commit"],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode("utf-8", "replace").strip())
    sha = proc.stdout.decode().strip()
    run(git_dir, "update-ref", f"refs/heads/{branch}", sha)
    run(git_dir, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    return sha


def commit_files(git_dir: Path, branch: str, files: dict[str, str],
                 author: str, email: str, message: str,
                 parent: str = "") -> str:
    """Commit `files` onto `branch` with plumbing only — no worktree.

    The generalisation of `seed_initial_commit`, which can only ever write a
    root commit: `mktree` builds one flat tree, so a path containing a slash has
    nowhere to go. This stages through a scratch index instead, which is what
    makes `docs/overview.md` land in a `docs` tree rather than fail.

    `parent` empty writes a root commit. Otherwise the parent's tree is read in
    first, so the result is that commit plus these files rather than a tree
    holding only them.
    """
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        if parent:
            run(git_dir, "read-tree", parent, env=env)
        for rel, content in files.items():
            blob = run(git_dir, "hash-object", "-w", "--stdin",
                       stdin=content.encode()).strip()
            run(git_dir, "update-index", "--add", "--cacheinfo",
                f"100644,{blob},{rel}", env=env)
        tree = run(git_dir, "write-tree", env=env).strip()

    args = ["-c", f"user.name={author}", "-c", f"user.email={email}",
            "--git-dir", str(git_dir), "commit-tree", tree, "-m", message]
    if parent:
        args += ["-p", parent]
    proc = subprocess.run(["git", *args], capture_output=True, check=False)
    if proc.returncode != 0:
        raise GitError(proc.stderr.decode("utf-8", "replace").strip())
    sha = proc.stdout.decode().strip()
    run(git_dir, "update-ref", f"refs/heads/{branch}", sha)
    return sha


def delete_repo(git_dir: Path) -> None:
    """Only ever called on a path we built under REPOS_DIR."""
    import shutil

    resolved = git_dir.resolve()
    if config.REPOS_DIR.resolve() not in resolved.parents:
        raise GitError("refusing to delete a path outside the repo store")
    shutil.rmtree(resolved)


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #

def is_empty(git_dir: Path) -> bool:
    proc = subprocess.run(
        ["git", "--git-dir", str(git_dir), "rev-parse", "--verify", "HEAD"],
        capture_output=True, check=False,
    )
    return proc.returncode != 0


def head_branch(git_dir: Path) -> str:
    try:
        ref = run(git_dir, "symbolic-ref", "--short", "HEAD").strip()
        return ref or "main"
    except GitError:
        return "main"


def branches(git_dir: Path) -> list[dict[str, Any]]:
    if is_empty(git_dir):
        return []
    fmt = FS.join(["%(refname:short)", "%(objectname)", "%(committerdate:iso-strict)",
                   "%(subject)"])
    out = run(git_dir, "for-each-ref", "--sort=-committerdate",
              f"--format={fmt}", "refs/heads")
    head = head_branch(git_dir)
    result = []
    for line in out.splitlines():
        if not line.strip():
            continue
        name, sha, date, subject = (line.split(FS) + [""] * 4)[:4]
        result.append({"name": name, "sha": sha, "date": date,
                       "subject": subject, "is_default": name == head})
    return result


def tags(git_dir: Path) -> list[dict[str, Any]]:
    if is_empty(git_dir):
        return []
    fmt = FS.join(["%(refname:short)", "%(objectname)", "%(creatordate:iso-strict)"])
    out = run(git_dir, "for-each-ref", "--sort=-creatordate",
              f"--format={fmt}", "refs/tags")
    result = []
    for line in out.splitlines():
        if not line.strip():
            continue
        name, sha, date = (line.split(FS) + [""] * 3)[:3]
        result.append({"name": name, "sha": sha, "date": date})
    return result


def resolve(git_dir: Path, ref: str) -> str:
    if not REF_RE.match(ref):
        raise GitError("invalid ref")
    return run(git_dir, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def _rev(ref: str) -> str:
    """A revision somebody else named, safe to hand to git as an argument.
    One that starts with a dash is an option: `--output=<path>` makes a read
    write a file."""
    if ref.startswith("-"):
        raise GitError("invalid ref")
    return ref


def _treeish(ref: str, path: str) -> str:
    ref, path = _rev(ref), path.strip("/")
    return f"{ref}:{path}" if path else f"{ref}:"


def list_tree(git_dir: Path, ref: str, path: str = "") -> list[dict[str, Any]]:
    """One directory level, sorted dirs-first like a file browser expects."""
    out = run(git_dir, "ls-tree", "-z", "--long", _treeish(ref, path), text=False)
    entries: list[dict[str, Any]] = []
    for chunk in out.split(b"\0"):
        if not chunk:
            continue
        meta, _, raw_name = chunk.partition(b"\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        mode, otype, sha = parts[0].decode(), parts[1].decode(), parts[2].decode()
        size = parts[3].decode() if len(parts) > 3 else "-"
        name = raw_name.decode("utf-8", "replace")
        entries.append({
            "name": name,
            "path": f"{path.strip('/')}/{name}".lstrip("/"),
            "type": "dir" if otype == "tree" else ("submodule" if otype == "commit" else "file"),
            "mode": mode,
            "sha": sha,
            "size": int(size) if size.isdigit() else None,
        })
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return entries


def object_type(git_dir: Path, ref: str, path: str) -> str:
    return run(git_dir, "cat-file", "-t", _treeish(ref, path)).strip()


def read_blob(git_dir: Path, ref: str, path: str) -> dict[str, Any]:
    spec = _treeish(ref, path)
    size = int(run(git_dir, "cat-file", "-s", spec).strip())
    name = path.rsplit("/", 1)[-1]
    info: dict[str, Any] = {
        "path": path, "name": name, "size": size,
        "binary": False, "truncated": False, "content": None,
        "mime": mimetypes.guess_type(name)[0] or "application/octet-stream",
    }
    if size > config.MAX_BLOB_BYTES:
        info["truncated"] = True
        return info
    raw = run(git_dir, "cat-file", "blob", spec, text=False)
    if b"\0" in raw[:8000]:
        info["binary"] = True
        return info
    try:
        info["content"] = raw.decode("utf-8")
    except UnicodeDecodeError:
        info["binary"] = True
    return info


def raw_blob(git_dir: Path, ref: str, path: str) -> bytes:
    return run(git_dir, "cat-file", "blob", _treeish(ref, path), text=False)


def _parse_log(out: str) -> list[dict[str, Any]]:
    commits = []
    for record in out.split(RS):
        record = record.strip("\n")
        if not record.strip():
            continue
        f = record.split(FS)
        if len(f) < 9:
            continue
        commits.append({
            "sha": f[0], "short_sha": f[1],
            "author": {"name": f[2], "email": f[3]},
            "authored_at": f[4],
            "committer": {"name": f[5]}, "committed_at": f[6],
            "subject": f[7], "body": f[8].strip(),
        })
    return commits


def log(
    git_dir: Path, ref: str, path: str = "", limit: int = 30, skip: int = 0
) -> list[dict[str, Any]]:
    if is_empty(git_dir):
        return []
    args = ["log", f"--format={_LOG_FMT}", f"-n{limit}", f"--skip={skip}", _rev(ref)]
    if path:
        args += ["--", path]
    return _parse_log(run(git_dir, *args))


def commit_count(git_dir: Path, ref: str) -> int:
    if is_empty(git_dir):
        return 0
    try:
        return int(run(git_dir, "rev-list", "--count", _rev(ref)).strip())
    except (GitError, ValueError):
        return 0


def last_commits_for(
    git_dir: Path, ref: str, paths: list[str]
) -> dict[str, dict[str, Any]]:
    """Latest commit touching each path — what the file browser shows per row."""
    out: dict[str, dict[str, Any]] = {}
    for p in paths[:400]:
        try:
            commits = log(git_dir, ref, p, limit=1)
        except GitError:
            continue
        if commits:
            c = commits[0]
            out[p] = {"sha": c["sha"], "short_sha": c["short_sha"],
                      "subject": c["subject"], "committed_at": c["committed_at"],
                      "author": c["author"]["name"]}
    return out


def commits_ahead(git_dir: Path, base: str, head: str) -> int:
    """How many commits `head` has that `base` does not.

    Zero means there is nothing to review, which is the difference between a
    branch worth opening a pull for and one the agent never wrote to.
    """
    try:
        out = run(git_dir, "rev-list", "--count", f"{_rev(base)}..{head}")
    except GitError:
        return 0
    return int(out.strip() or 0)


def commit(git_dir: Path, sha: str) -> dict[str, Any]:
    sha = _rev(sha)
    commits = _parse_log(run(git_dir, "log", "-1", f"--format={_LOG_FMT}", sha))
    if not commits:
        raise GitError("commit not found")
    info = commits[0]
    parents = run(git_dir, "rev-list", "--parents", "-n1", sha).split()[1:]
    info["parents"] = parents
    patch = run(git_dir, "show", "--format=", "--no-color", "--find-renames",
                "--patch", sha)
    info["files"] = parse_diff(patch)
    info["stats"] = diff_stats(info["files"])
    return info


def diff_refs(git_dir: Path, base: str, head: str) -> dict[str, Any]:
    base = _rev(base)
    patch = run(git_dir, "diff", "--no-color", "--find-renames",
                f"{base}...{head}")
    files = parse_diff(patch)
    commits = _parse_log(
        run(git_dir, "log", f"--format={_LOG_FMT}", f"{base}..{head}")
    )
    return {"files": files, "stats": diff_stats(files), "commits": commits}


def diff_stat(git_dir: Path, base: str, head: str) -> dict[str, Any]:
    """Files, additions and deletions between two refs, without the patch.
    `--numstat` is one line per file, which is what an evidence view needs
    and a fraction of what `diff_refs` parses."""
    out = run(git_dir, "diff", "--numstat", "--find-renames", f"{_rev(base)}...{head}")
    files, adds, dels = [], 0, 0
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        a, d, path = parts
        files.append({"path": path, "additions": int(a) if a.isdigit() else 0,
                      "deletions": int(d) if d.isdigit() else 0,
                      "binary": not a.isdigit()})
        adds += int(a) if a.isdigit() else 0
        dels += int(d) if d.isdigit() else 0
    return {"files": files, "stats": {"files": len(files), "additions": adds,
                                      "deletions": dels}}


def changes(git_dir: Path, base: str, head: str) -> list[dict[str, Any]]:
    """Every path a diff touches, with what the classifier needs and the
    patch text left out: status, old and new mode, line counts, and whether
    git could count the lines at all. `--raw` for modes and renames,
    `--numstat` for sizes; both follow renames, so a rename shows once with
    both names."""
    base = _rev(base)
    raw = run(git_dir, "diff", "--raw", "--find-renames", "-z", f"{base}...{head}",
              text=False)
    out: dict[str, dict[str, Any]] = {}
    fields = [f for f in raw.split(b"\0")]
    i = 0
    while i < len(fields):
        meta = fields[i].decode("utf-8", "replace")
        if not meta.startswith(":"):
            i += 1
            continue
        parts = meta[1:].split()
        if len(parts) < 5:
            i += 1
            continue
        old_mode, new_mode, status = parts[0], parts[1], parts[4]
        path = fields[i + 1].decode("utf-8", "replace") if i + 1 < len(fields) else ""
        old_path = None
        if status[0] in ("R", "C") and i + 2 < len(fields):
            old_path, path = path, fields[i + 2].decode("utf-8", "replace")
            i += 3
        else:
            i += 2
        out[path] = {"path": path, "old_path": old_path, "status": status[0],
                     "old_mode": old_mode, "new_mode": new_mode,
                     "additions": 0, "deletions": 0, "binary": False}
    stat = run(git_dir, "diff", "--numstat", "--find-renames", "-z", f"{base}...{head}",
               text=False)
    for chunk in stat.split(b"\0"):
        parts = chunk.decode("utf-8", "replace").split("\t", 2)
        if len(parts) < 3:
            continue
        a, d, path = parts
        # A rename in numstat -z is "a\td\t" followed by two NUL-separated
        # names; the new name is what the raw pass keyed on, so the empty
        # third field is looked past.
        entry = out.get(path)
        if entry is None:
            continue
        entry["binary"] = not a.isdigit()
        entry["additions"] = int(a) if a.isdigit() else 0
        entry["deletions"] = int(d) if d.isdigit() else 0
    return list(out.values())


def merge_base(git_dir: Path, a: str, b: str) -> str | None:
    try:
        return run(git_dir, "merge-base", _rev(a), _rev(b)).strip() or None
    except GitError:
        return None


def repo_size_bytes(git_dir: Path) -> int:
    total = 0
    for p in git_dir.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


# --------------------------------------------------------------------------- #
# unified diff parsing
# --------------------------------------------------------------------------- #

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def parse_diff(patch: str) -> list[dict[str, Any]]:
    """Turn `git diff` output into structures the UI can render directly."""
    files: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    hunk: dict[str, Any] | None = None
    old_no = new_no = 0

    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            current = {
                "old_path": None, "new_path": None, "status": "modified",
                "binary": False, "hunks": [], "additions": 0, "deletions": 0,
            }
            files.append(current)
            hunk = None
            continue
        if current is None:
            continue
        if line.startswith("new file mode"):
            current["status"] = "added"
        elif line.startswith("deleted file mode"):
            current["status"] = "deleted"
        elif line.startswith("rename from "):
            current["status"] = "renamed"
            current["old_path"] = line[len("rename from "):]
        elif line.startswith("rename to "):
            current["new_path"] = line[len("rename to "):]
        elif line.startswith("Binary files") or line.startswith("GIT binary patch"):
            current["binary"] = True
        elif line.startswith("--- "):
            p = line[4:]
            current["old_path"] = None if p == "/dev/null" else p[2:] if p.startswith(("a/", "b/")) else p
        elif line.startswith("+++ "):
            p = line[4:]
            current["new_path"] = None if p == "/dev/null" else p[2:] if p.startswith(("a/", "b/")) else p
        elif line.startswith("@@"):
            m = _HUNK_RE.match(line)
            if not m:
                continue
            old_no, new_no = int(m.group(1)), int(m.group(3))
            hunk = {"header": line, "context": (m.group(5) or "").strip(), "lines": []}
            current["hunks"].append(hunk)
        elif hunk is not None:
            if line.startswith("+"):
                hunk["lines"].append({"type": "add", "old": None, "new": new_no,
                                      "text": line[1:]})
                new_no += 1
                current["additions"] += 1
            elif line.startswith("-"):
                hunk["lines"].append({"type": "del", "old": old_no, "new": None,
                                      "text": line[1:]})
                old_no += 1
                current["deletions"] += 1
            elif line.startswith(" "):
                hunk["lines"].append({"type": "ctx", "old": old_no, "new": new_no,
                                      "text": line[1:]})
                old_no += 1
                new_no += 1
            elif line.startswith("\\"):
                continue

    for f in files:
        f["path"] = f["new_path"] or f["old_path"] or "(unknown)"
    return files


def diff_stats(files: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "files": len(files),
        "additions": sum(f["additions"] for f in files),
        "deletions": sum(f["deletions"] for f in files),
    }


# --------------------------------------------------------------------------- #
# merging
# --------------------------------------------------------------------------- #

MERGE_METHODS = ("merge", "squash", "rebase")


class MergeConflict(GitError):
    """`head` cannot land on `base` without a person choosing sides."""

    def __init__(self, files: list[str]):
        super().__init__("merge conflict in " + ", ".join(files))
        self.files = files


def _merge_tree(git_dir: Path, base: str, head: str,
                merge_base: str | None = None) -> tuple[str, list[str]]:
    """Three-way merge `head` into `base` in the object store, no worktree.

    Returns the merged tree and the conflicted paths. A conflicted tree is
    still written — with markers — but it never reaches a commit here.
    """
    args = ["merge-tree", "--write-tree", "--name-only"]
    if merge_base:
        args.append(f"--merge-base={merge_base}")
    cmd = ["git", "--git-dir", str(git_dir), *args, base, head]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode not in (0, 1):
        raise GitError(proc.stderr.decode("utf-8", "replace").strip()
                       or "merge-tree failed", proc.returncode)
    head_part = out.split("\n\n", 1)[0].splitlines()
    tree = head_part[0].strip() if head_part else ""
    if not tree:
        raise GitError("merge-tree produced no tree")
    conflicts = list(dict.fromkeys(p for p in head_part[1:] if p))
    return tree, conflicts


def _commit_tree(git_dir: Path, tree: str, parents: list[str], message: str,
                 author: str, email: str, author_date: str = "",
                 committer: str = "", committer_email: str = "") -> str:
    env = {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": committer or author,
           "GIT_COMMITTER_EMAIL": committer_email or email}
    if author_date:
        env["GIT_AUTHOR_DATE"] = author_date
    args = ["commit-tree", tree]
    for p in parents:
        args += ["-p", p]
    return run(git_dir, *args, stdin=message.encode(), env=env).strip()


def merge_status(git_dir: Path, base: str, head: str) -> dict[str, Any]:
    """What a merge of `head` into `base` would meet, without doing it.

    `merge-tree` writes the candidate tree into the object store; that is a
    loose, unreferenced object `git gc` will drop, and the price of an answer
    that is git's rather than a guess.
    """
    out: dict[str, Any] = {"mergeable": False, "conflicts": [], "ahead": 0,
                           "behind": 0, "fast_forward": False}
    try:
        base_sha, head_sha = resolve(git_dir, base), resolve(git_dir, head)
    except GitError:
        return out
    out["ahead"] = commits_ahead(git_dir, base_sha, head_sha)
    out["behind"] = commits_ahead(git_dir, head_sha, base_sha)
    if out["ahead"] == 0:
        return out
    mb = merge_base(git_dir, base_sha, head_sha)
    out["fast_forward"] = mb == base_sha
    if mb is None:
        return out
    try:
        _, conflicts = _merge_tree(git_dir, base_sha, head_sha)
    except GitError:
        return out
    out["conflicts"] = conflicts
    out["mergeable"] = not conflicts
    return out


class RefMoved(GitError):
    """The branch is not where the caller's decision said it was."""


def merge_branch(git_dir: Path, base: str, head: str, method: str,
                 message: str, author: str, email: str, *,
                 expect_head: str = "", expect_base: str = "") -> str:
    """Land `head` on `base` the way a forge does and return the new tip.

    `merge` writes a merge commit with both parents, even when a fast-forward
    would do — the history keeps the fact that this was a pull. `squash`
    writes the merged tree as one commit on `base`. `rebase` replays each of
    the branch's commits on `base` in order, keeping authorship and dropping
    merge commits, with the merger as committer.

    The final `update-ref` names the tip it expects, so a push that lands on
    `base` while this runs makes the merge fail rather than overwrite it.
    `expect_head` and `expect_base` are the SHAs a decision was made on: a
    caller that passes them refuses to merge anything else, because a
    decision is about one pair of trees and no other (rule 33).
    """
    if method not in MERGE_METHODS:
        raise GitError(f"unknown merge method: {method}")
    base_sha, head_sha = resolve(git_dir, base), resolve(git_dir, head)
    if expect_head and head_sha != expect_head:
        raise RefMoved(f"{head} moved since the decision ({expect_head[:7]} -> {head_sha[:7]})")
    if expect_base and base_sha != expect_base:
        raise RefMoved(f"{base} moved since the decision ({expect_base[:7]} -> {base_sha[:7]})")
    if commits_ahead(git_dir, base_sha, head_sha) == 0:
        raise GitError("nothing to merge: the branch has no commits the base lacks")
    if merge_base(git_dir, base_sha, head_sha) is None:
        raise GitError("the branches share no history")

    if method == "rebase":
        tip = base_sha
        shas = run(git_dir, "rev-list", "--reverse", "--no-merges",
                   f"{base_sha}..{head_sha}").split()
        for sha in shas:
            an, ae, ad, body = run(
                git_dir, "log", "-1", f"--format=%an{FS}%ae{FS}%aI{FS}%B", sha
            ).split(FS, 3)
            parent = run(git_dir, "rev-parse", f"{sha}^").strip()
            tree, conflicts = _merge_tree(git_dir, tip, sha, merge_base=parent)
            if conflicts:
                raise MergeConflict(conflicts)
            tip = _commit_tree(git_dir, tree, [tip], body, an, ae, ad,
                               committer=author, committer_email=email)
        new = tip
    else:
        tree, conflicts = _merge_tree(git_dir, base_sha, head_sha)
        if conflicts:
            raise MergeConflict(conflicts)
        parents = [base_sha, head_sha] if method == "merge" else [base_sha]
        new = _commit_tree(git_dir, tree, parents, message, author, email)

    run(git_dir, "update-ref", f"refs/heads/{base}", new, base_sha)
    return new
