"""Merging a pull request lands the branch the way GitHub's button does.

Before this the merge was a fast-forward and nothing else, so the first commit
to reach the default branch after a card started made every open pull
unmergeable ("base has moved on"). Now the base may be wherever it is: a
merge commit, a squash or a rebase lands the branch, and only a real conflict
stops it, naming the files.
"""
from __future__ import annotations

import subprocess

from gatekeep import gitcmd


def _gd(repo):
    return gitcmd.repo_path(repo["owner"], repo["name"])


def _commit(repo, branch: str, files: dict[str, str], message: str,
            parent_ref: str = "", author: str = "Ada", email: str = "ada@x") -> str:
    gd = _gd(repo)
    parent = gitcmd.resolve(gd, parent_ref or branch) if (parent_ref or _has(gd, branch)) else ""
    return gitcmd.commit_files(gd, branch, files, author, email, message, parent)


def _has(gd, ref: str) -> bool:
    try:
        gitcmd.resolve(gd, ref)
        return True
    except gitcmd.GitError:
        return False


def _git(repo, *args: str) -> str:
    return subprocess.run(["git", "--git-dir", str(_gd(repo)), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def _open(user, repo, head: str, title: str = "Add feature") -> dict:
    res = user.post(f"/api/repos/{repo['full_name']}/pulls",
                    json={"title": title, "body": "why", "head_branch": head})
    assert res.status_code == 201, res.text
    return res.json()


def _diverged(user, repo, *, conflict: bool = False):
    """A branch with two commits and a base that moved on after it forked."""
    main = repo["default_branch"]
    _commit(repo, "feat", {"feat.txt": "one\n"}, "feat: one", parent_ref=main,
            author="Agent", email="agent@x")
    _commit(repo, "feat", {"feat.txt": "one\ntwo\n"}, "feat: two",
            author="Agent", email="agent@x")
    moved = {"feat.txt": "theirs\n"} if conflict else {"other.txt": "moved\n"}
    _commit(repo, main, moved, "chore: base moves on")
    return _open(user, repo, "feat")


class TestMergeStatus:
    def test_a_moved_base_is_still_mergeable(self, user, repo):
        pull = _diverged(user, repo)
        got = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()
        m = got["merge"]
        assert m["mergeable"] is True
        assert m["conflicts"] == []
        assert m["ahead"] == 2 and m["behind"] == 1
        assert m["fast_forward"] is False
        assert m["defaults"]["merge"]["title"] == \
            f"Merge pull request #{pull['number']} from feat"
        assert m["defaults"]["squash"]["title"] == f"Add feature (#{pull['number']})"
        assert m["defaults"]["squash"]["message"] == "* feat: one\n* feat: two"

    def test_a_conflict_is_reported_with_its_files(self, user, repo):
        pull = _diverged(user, repo, conflict=True)
        got = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()
        assert got["merge"]["mergeable"] is False
        assert got["merge"]["conflicts"] == ["feat.txt"]

    def test_a_merged_pull_has_no_status(self, user, repo):
        pull = _diverged(user, repo)
        user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        got = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()
        assert got["merge"] is None
        assert got["pull"]["merge_method"] == "merge"
        assert got["pull"]["merge_sha"] == _git(repo, "rev-parse", repo["default_branch"])


class TestMergeCommit:
    def test_a_moved_base_merges_with_a_merge_commit(self, user, repo):
        pull = _diverged(user, repo)
        main = repo["default_branch"]
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        assert res.status_code == 200, res.text
        tip = _git(repo, "rev-parse", main)
        assert tip == res.json()["sha"] != before
        parents = _git(repo, "rev-list", "--parents", "-n1", tip).split()[1:]
        assert parents == [before, _git(repo, "rev-parse", "feat")]
        assert _git(repo, "show", f"{tip}:feat.txt") == "one\ntwo"
        assert _git(repo, "show", f"{tip}:other.txt") == "moved"
        assert _git(repo, "log", "-1", "--format=%B", tip).strip() == \
            f"Merge pull request #{pull['number']} from feat\n\nAdd feature"
        assert _git(repo, "log", "-1", "--format=%an", tip) == "tester"
        assert user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["pull"]["state"] == "merged"

    def test_a_fast_forwardable_branch_still_gets_a_merge_commit(self, user, repo):
        """Like GitHub: the history keeps the fact that this was a pull."""
        main = repo["default_branch"]
        _commit(repo, "feat", {"f": "1"}, "feat", parent_ref=main)
        pull = _open(user, repo, "feat")
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        assert res.status_code == 200, res.text
        tip = _git(repo, "rev-parse", main)
        assert _git(repo, "rev-list", "--parents", "-n1", tip).split()[1:] == \
            [before, _git(repo, "rev-parse", "feat")]

    def test_the_commit_text_can_be_edited(self, user, repo):
        pull = _diverged(user, repo)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "merge", "commit_title": "Land feature",
                              "commit_message": "Reviewed by hand."})
        assert res.status_code == 200, res.text
        assert _git(repo, "log", "-1", "--format=%B", res.json()["sha"]).strip() == \
            "Land feature\n\nReviewed by hand."

    def test_a_conflict_refuses_and_names_the_files(self, user, repo):
        pull = _diverged(user, repo, conflict=True)
        main = repo["default_branch"]
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        assert res.status_code == 409, res.text
        assert res.json()["detail"]["conflicts"] == ["feat.txt"]
        assert _git(repo, "rev-parse", main) == before
        assert user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["pull"]["state"] == "open"

    def test_a_branch_with_nothing_new_cannot_merge(self, user, repo):
        main = repo["default_branch"]
        _git(repo, "update-ref", "refs/heads/same", _git(repo, "rev-parse", main))
        pull = _open(user, repo, "same")
        got = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()
        assert got["merge"]["mergeable"] is False and got["merge"]["ahead"] == 0
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        assert res.status_code == 409
        assert "nothing to merge" in res.json()["detail"]

    def test_an_unknown_method_is_refused(self, user, repo):
        pull = _diverged(user, repo)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "octopus"})
        assert res.status_code == 422


class TestSquash:
    def test_squash_lands_one_commit_on_the_base(self, user, repo):
        pull = _diverged(user, repo)
        main = repo["default_branch"]
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "squash"})
        assert res.status_code == 200, res.text
        tip = _git(repo, "rev-parse", main)
        assert _git(repo, "rev-list", "--parents", "-n1", tip).split()[1:] == [before]
        assert _git(repo, "show", f"{tip}:feat.txt") == "one\ntwo"
        assert _git(repo, "show", f"{tip}:other.txt") == "moved"
        assert _git(repo, "log", "-1", "--format=%B", tip).strip() == \
            f"Add feature (#{pull['number']})\n\n* feat: one\n* feat: two"
        assert user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["pull"]["merge_method"] == "squash"

    def test_squash_conflict_refuses(self, user, repo):
        pull = _diverged(user, repo, conflict=True)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "squash"})
        assert res.status_code == 409


class TestRebase:
    def test_rebase_replays_the_commits_in_order(self, user, repo):
        pull = _diverged(user, repo)
        main = repo["default_branch"]
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "rebase"})
        assert res.status_code == 200, res.text
        tip = _git(repo, "rev-parse", main)
        log = _git(repo, "log", "--format=%s|%an|%cn", f"{before}..{tip}").splitlines()
        assert log == ["feat: two|Agent|tester", "feat: one|Agent|tester"]
        assert all(len(_git(repo, "rev-list", "--parents", "-n1", s).split()) == 2
                   for s in _git(repo, "rev-list", f"{before}..{tip}").split())
        assert _git(repo, "show", f"{tip}:feat.txt") == "one\ntwo"
        assert _git(repo, "show", f"{tip}:other.txt") == "moved"
        assert _git(repo, "rev-parse", "feat") != tip, "the branch itself is left alone"

    def test_rebase_conflict_refuses_and_leaves_the_base(self, user, repo):
        pull = _diverged(user, repo, conflict=True)
        main = repo["default_branch"]
        before = _git(repo, "rev-parse", main)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "rebase"})
        assert res.status_code == 409, res.text
        assert res.json()["detail"]["conflicts"] == ["feat.txt"]
        assert _git(repo, "rev-parse", main) == before
