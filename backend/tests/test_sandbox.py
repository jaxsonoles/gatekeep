"""The run sandbox: a same-account run's CLI inside bubblewrap.

Real bwrap, never a real model: the CLI is a shell script that reports what
it can and cannot see from inside. Skipped where bwrap cannot build a
namespace, which is the same host condition that makes a visitor's preview
refuse rather than run open.
"""
from __future__ import annotations

import os
import stat
import subprocess

import pytest

from gatekeep import config, worker
from gatekeep.db import cursor

from test_pipeline import drain, open_issue, send  # noqa: E402

needs_bwrap = pytest.mark.skipif(not worker.sandbox_usable(),
                                 reason="bwrap is not usable on this host")


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    """A home of our own, so the test never touches the real ~/.claude and can
    plant something the run must not be able to read."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude.json").write_text("{}")
    (home / ".secret").write_text("the account's private file\n")
    monkeypatch.setenv("HOME", str(home))
    return home


def _looking_cli(tmp_path, monkeypatch, db_path: str, home: str):
    """Reports, as messages, what it can reach. Writes one file so the run
    lands a commit like any other."""
    script = tmp_path / "looking-agent"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "say() { echo '{\"type\":\"assistant\",\"message\":{\"content\":"
        "[{\"type\":\"text\",\"text\":\"'\"$1\"'\"}]}}'; }\n"
        f"test -r '{home}/.secret' && say 'SAW SECRET' || say 'secret hidden'\n"
        f"test -e '{db_path}' && say 'SAW DB' || say 'db hidden'\n"
        f"touch '{home}/.claude/wrote' && say 'CLAUDE DIR WRITABLE'\n"
        "git status --porcelain >/dev/null 2>&1 && say 'GIT OK' || say 'git broken'\n"
        "git log -1 --format=%h >/dev/null 2>&1 && say 'HISTORY OK'\n"
        "test -r /etc/hosts && say 'ETC OK'\n"
        "test \"$HOME\" = '" + home + "' && say 'HOME KEPT'\n"
        "printf 'x\\n' > OUT.md\n"
        "echo '{\"type\":\"result\",\"result\":\"looked around\",\"num_turns\":1}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


def _said(user, run_id) -> list[str]:
    events = user.get(f"/api/runs/{run_id}").json()["events"]
    return [e["message"] for e in events if e["kind"] == "message"]


@needs_bwrap
class TestInsideTheSandbox:
    def test_the_home_and_the_database_are_gone_and_the_work_still_lands(
            self, user, repo, agent, tmp_path, monkeypatch, fake_home):
        monkeypatch.setattr(config, "RUN_SANDBOX", True)
        _looking_cli(tmp_path, monkeypatch, str(config.DB_PATH), str(fake_home))
        issue = open_issue(user, repo, "look around")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        said = _said(user, run["id"])
        assert detail["run"]["status"] == "succeeded", (detail["run"]["summary"], said)
        assert "secret hidden" in said and "SAW SECRET" not in said
        assert "db hidden" in said and "SAW DB" not in said
        assert "CLAUDE DIR WRITABLE" in said
        assert "GIT OK" in said and "HISTORY OK" in said
        assert "ETC OK" in said and "HOME KEPT" in said
        assert (fake_home / ".claude" / "wrote").exists(), "~/.claude is the real one"
        assert detail["run"]["commit_sha"], "the work still lands"
        assert any("(sandboxed)" in e["message"] for e in detail["events"])
        assert any(e["message"].startswith("sandboxed:") for e in detail["events"])

    def test_the_worktree_is_torn_down_as_usual(
            self, user, repo, agent, tmp_path, monkeypatch, fake_home):
        monkeypatch.setattr(config, "RUN_SANDBOX", True)
        _looking_cli(tmp_path, monkeypatch, str(config.DB_PATH), str(fake_home))
        issue = open_issue(user, repo, "tidy")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        assert not (config.WORK_DIR / f"run-{run['id']}").exists()

    def test_the_default_branch_is_untouched(
            self, user, repo, agent, tmp_path, monkeypatch, fake_home):
        monkeypatch.setattr(config, "RUN_SANDBOX", True)
        _looking_cli(tmp_path, monkeypatch, str(config.DB_PATH), str(fake_home))
        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        before = subprocess.run(["git", "--git-dir", str(git_dir), "rev-parse",
                                 repo["default_branch"]], capture_output=True,
                                text=True, check=True).stdout.strip()
        issue = open_issue(user, repo, "stay put")
        send(user, repo, issue["card_number"], "implement", agent)
        drain()
        after = subprocess.run(["git", "--git-dir", str(git_dir), "rev-parse",
                                repo["default_branch"]], capture_output=True,
                               text=True, check=True).stdout.strip()
        assert before == after


class TestTheSwitch:
    def test_off_means_no_bwrap_in_the_command(
            self, user, repo, agent, tmp_path, monkeypatch, fake_home):
        monkeypatch.setattr(config, "RUN_SANDBOX", False)
        _looking_cli(tmp_path, monkeypatch, str(config.DB_PATH), str(fake_home))
        issue = open_issue(user, repo, "open")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert not any("sandboxed" in e["message"] for e in detail["events"])
        assert "SAW SECRET" in _said(user, run["id"]), "unsandboxed, the home is there"

    def test_on_without_bwrap_refuses_rather_than_runs_open(
            self, user, repo, agent, tmp_path, monkeypatch, fake_home):
        monkeypatch.setattr(config, "RUN_SANDBOX", True)
        monkeypatch.setattr(config, "BWRAP_BIN", "/nonexistent/bwrap")
        _looking_cli(tmp_path, monkeypatch, str(config.DB_PATH), str(fake_home))
        issue = open_issue(user, repo, "no bwrap")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "failed"
        assert "bwrap" in detail["run"]["summary"]
        assert _said(user, run["id"]) == [], "the CLI never started"

    def test_the_argv_names_only_what_a_run_needs(self, tmp_path, monkeypatch, fake_home):
        worktree = tmp_path / "work" / "run-9"
        worktree.mkdir(parents=True)
        git_dir = tmp_path / "repos" / "o" / "r.git"
        (git_dir / "worktrees" / "run-9").mkdir(parents=True)
        prompt = tmp_path / "run-9.system-prompt"
        prompt.write_text("x")
        argv = worker.sandbox_argv(worktree, git_dir, [prompt, None])
        joined = " ".join(argv)
        assert f"--tmpfs {fake_home}" in joined
        assert f"--bind-try {fake_home}/.claude {fake_home}/.claude" in joined
        assert f"--ro-bind {git_dir} {git_dir}" in joined
        assert f"--bind {git_dir}/worktrees/run-9 {git_dir}/worktrees/run-9" in joined
        assert f"--bind {worktree} {worktree} --chdir {worktree}" in joined
        assert f"--ro-bind-try {prompt} {prompt}" in joined
        assert "--unshare-pid" in argv and "--unshare-net" not in argv
        assert argv[-1] == "--"
        assert str(tmp_path / "repos") + " " not in joined, "the repo store is not bound"

    def test_a_run_with_no_repository_gets_no_repository(self, tmp_path, monkeypatch,
                                                         fake_home):
        """An automation's task run may reach nothing. Then nothing is bound:
        the working directory exists and the repo store still does not."""
        workdir = tmp_path / "work" / "task-3"
        workdir.mkdir(parents=True)
        (tmp_path / "repos" / "o" / "r.git").mkdir(parents=True)
        argv = worker.sandbox_argv(workdir, None, [None, None])
        joined = " ".join(argv)
        assert f"--bind {workdir} {workdir} --chdir {workdir}" in joined
        assert str(tmp_path / "repos") not in joined
        assert argv[-1] == "--"
