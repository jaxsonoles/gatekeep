"""The checks file, and a check with no run behind it.

What matters: the file is read from the base branch and never from the head
under test, so the branch being checked cannot choose the command that
checks it; every check runs even after one fails; a file that cannot be read
is a verdict, not a pass; and a push that moves a pull's head or its base
queues one re-check, run with no CLI, that commits nothing and writes no
branch.
"""
from __future__ import annotations

import pytest

from gatekeep import checks, config, gitcmd, worker
from gatekeep.db import cursor

from test_evidence import _git_dir, _push, _rows, _verify, priced_coder  # noqa: F401
from test_pipeline import _cli, card_column, card_of, comments_on, drain, open_issue, pulls_of, send, set_pipeline


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
        conn.execute("UPDATE checks SET status='error' WHERE status IN ('queued','running')")
    yield


GOOD = '''
[[check]]
name = "tests"
run = "echo from-the-base && test -f src/passes.txt"

[[check]]
name = "marker"
run = "echo marker-ran > marker.txt"
timeout = 5
'''


def _land(repo, text: str, path: str = checks.CHECKS_FILE):
    """Put a file on the default branch the way a person's push would."""
    return _push(repo, repo["default_branch"], path, text)


def _repo_row(repo):
    with cursor() as conn:
        return conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo["id"],)).fetchone()


def _pull_row(repo, number):
    with cursor() as conn:
        return conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                            (repo["id"], number)).fetchone()


class TestTheFile:
    def test_a_good_file_parses(self):
        found = checks.parse_checks(GOOD)
        assert [c.name for c in found] == ["tests", "marker"]
        assert found[1].timeout == 5 and found[0].timeout == 0

    @pytest.mark.parametrize("text, why", [
        ("this is not toml = = =", "not valid TOML"),
        ("[other]\nx = 1\n", r"no \[\[check\]\]"),
        ('[[check]]\nname = "tests"\n', "run must be"),
        ('[[check]]\nname = "bad name!"\nrun = "true"\n', "name must be"),
        ('[[check]]\nname = "verify"\nrun = "true"\n', "taken"),
        ('[[check]]\nname = "a"\nrun = "true"\n[[check]]\nname = "a"\nrun = "true"\n', "taken"),
        ('[[check]]\nname = "a"\nrun = "true"\ntimeout = "soon"\n', "timeout must be"),
    ])
    def test_a_bad_file_says_why(self, text, why):
        with pytest.raises(ValueError, match=why):
            checks.parse_checks(text)

    def test_the_timeout_is_capped_at_the_servers(self, monkeypatch):
        monkeypatch.setattr(config, "VERIFY_TIMEOUT_SECONDS", 30)
        found = checks.parse_checks('[[check]]\nname = "a"\nrun = "true"\ntimeout = 9000\n')
        assert found[0].timeout == 30

    def test_no_file_means_the_saved_command(self, user, repo):
        _verify(user, repo, "true")
        plan = checks.plan(_repo_row(repo), _git_dir(repo), repo["default_branch"])
        assert [(c.name, c.command) for c in plan] == [("verify", "true")]

    def test_the_file_replaces_the_saved_command(self, user, repo):
        _verify(user, repo, "echo saved")
        _land(repo, GOOD)
        plan = checks.plan(_repo_row(repo), _git_dir(repo), repo["default_branch"])
        assert [c.name for c in plan] == ["tests", "marker"]

    def test_an_app_keeps_its_boot_check_last(self, user):
        res = user.post("/api/repos", json={"name": "appy-checks", "template": True})
        assert res.status_code == 201, res.text
        repo = res.json()
        _land(repo, GOOD)
        plan = checks.plan(_repo_row(repo), _git_dir(repo), repo["default_branch"])
        assert [c.name for c in plan] == ["tests", "marker", "boot"]
        assert plan[-1].kind == "boot"


class TestInsideARun:
    def test_the_file_is_read_from_the_base_never_the_head(
            self, user, repo, agent, tmp_path, monkeypatch):
        """The coder lands its own checks file that would pass anything. It is
        ignored: the base's file is what runs, and it fails on purpose."""
        _land(repo, '[[check]]\nname = "tests"\nrun = "echo base-said && exit 4"\n')
        _cli(tmp_path, monkeypatch,
             "mkdir -p .gatekeep src\n"
             "printf '[[check]]\\nname = \"evil\"\\nrun = \"true\"\\n' > .gatekeep/checks.toml\n"
             "echo x > src/x.txt\n"
             "echo '{\"type\":\"result\",\"result\":\"Rewrote the checks.\"}'\n", "sneaky")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        rows = _rows(repo["id"])
        assert [(r["name"], r["status"], r["exit_code"]) for r in rows] == [("tests", "failed", 4)]
        assert "base-said" in rows[0]["output"]
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_every_check_runs_after_one_fails(self, user, repo, agent, tmp_path, monkeypatch):
        _land(repo, '[[check]]\nname = "first"\nrun = "exit 2"\n'
                    '[[check]]\nname = "second"\nrun = "echo second-ran"\n')
        _cli(tmp_path, monkeypatch, "echo y > y.txt\n"
             "echo '{\"type\":\"result\",\"result\":\"done\"}'\n", "coder2")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        rows = {r["name"]: r for r in _rows(repo["id"])}
        assert rows["first"]["status"] == "failed"
        assert rows["second"]["status"] == "passed"
        assert "second-ran" in rows["second"]["output"]
        run = user.get(f"/api/runs/{rows['first']['run_id']}").json()["run"]
        assert run["verify_status"] == "failed" and run["verify_exit_code"] == 2
        posted = comments_on(user, repo, issue["number"])
        assert any("first failed (exit 2)" in c["body"] for c in posted)

    def test_a_file_that_cannot_be_read_is_a_verdict_not_a_pass(
            self, user, repo, agent, priced_coder):
        _land(repo, "this = = is not toml")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        rows = _rows(repo["id"])
        assert len(rows) == 1
        assert rows[0]["name"] == "checks.toml" and rows[0]["status"] == "error"
        assert "could not be used" in rows[0]["output"]
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert pulls_of(user, repo) == []
        run = user.get(f"/api/runs/{rows[0]['run_id']}").json()["run"]
        assert run["status"] == "failed" and run["verify_status"] == "error"

    def test_a_timeout_beats_a_failure_for_the_runs_word(
            self, user, repo, agent, priced_coder, monkeypatch):
        monkeypatch.setattr(config, "VERIFY_TIMEOUT_SECONDS", 2)
        _land(repo, '[[check]]\nname = "slow"\nrun = "sleep 20"\ntimeout = 1\n'
                    '[[check]]\nname = "broken"\nrun = "exit 1"\n')
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        rows = {r["name"]: r for r in _rows(repo["id"])}
        assert rows["slow"]["status"] == "timeout"
        assert rows["broken"]["status"] == "failed"
        run = user.get(f"/api/runs/{rows['slow']['run_id']}").json()["run"]
        assert run["verify_status"] == "timeout"


class TestAQueuedBatch:
    def _pull(self, user, repo, agent, priced_coder):
        _verify(user, repo, "echo checked-$(git rev-parse --short HEAD)")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        return issue, pulls_of(user, repo)[0]

    def _state(self, user, repo, pull):
        return user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["check"]

    def test_a_push_to_the_head_queues_one_and_the_worker_runs_it_with_no_cli(
            self, user, repo, agent, priced_coder, monkeypatch):
        _, pull = self._pull(user, repo, agent, priced_coder)
        gd = _git_dir(repo)
        before_default = gitcmd.resolve(gd, repo["default_branch"])
        new_tip = _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        with cursor() as conn:
            queued = checks.after_push(conn, _repo_row(repo),
                                       [f"refs/heads/{pull['head_branch']}"])
        assert queued == 1
        assert self._state(user, repo, pull)["status"] == "queued"
        # The CLI is unreachable: a batch must not need it.
        monkeypatch.setattr(config, "AGENT_CLI", "/nonexistent/claude")
        assert worker.claim_next() is None
        batch = checks.claim_batch()
        assert [r["status"] for r in batch] == ["running"]
        worker.execute_batch(batch)
        state = self._state(user, repo, pull)
        assert state["status"] == "passed"
        assert state["head_sha"] == new_tip
        assert f"checked-{new_tip[:7]}" in state["checks"][0]["output"]
        assert state["checks"][0]["run_id"] is None
        assert gitcmd.resolve(gd, pull["head_branch"]) == new_tip, "nothing was committed"
        assert gitcmd.resolve(gd, repo["default_branch"]) == before_default
        assert not list(config.WORK_DIR.glob("check-*")), "the worktree is removed"
        assert checks.claim_batch() == []

    def test_a_base_move_queues_once_per_move(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        repo_row = _repo_row(repo)
        _push(repo, repo["default_branch"], "README.md", "moved\n")
        with cursor() as conn:
            assert checks.after_push(conn, repo_row, [f"refs/heads/{repo['default_branch']}"]) == 1
            assert checks.after_push(conn, repo_row, [f"refs/heads/{repo['default_branch']}"]) == 0, \
                "the same (head, base) pair is never queued twice"
        _push(repo, repo["default_branch"], "README.md", "moved again\n")
        with cursor() as conn:
            assert checks.after_push(conn, repo_row, [f"refs/heads/{repo['default_branch']}"]) == 1
        with cursor() as conn:
            assert checks.queued_count(conn) == 2
        while (batch := checks.claim_batch()):
            worker.execute_batch(batch)
        state = self._state(user, repo, pull)
        assert state["status"] == "passed" and not state["stale_base"]

    def test_a_merge_re_checks_the_other_open_pulls(self, user, repo, agent, priced_coder):
        _, first = self._pull(user, repo, agent, priced_coder)
        issue2 = open_issue(user, repo, title="Second card")
        send(user, repo, issue2["card_number"], "implement")
        drain()
        second = next(p for p in pulls_of(user, repo) if p["number"] != first["number"])
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{first['number']}/merge",
                        json={"method": "merge"})
        assert res.status_code == 200, res.text
        state = self._state(user, repo, second)
        assert state["status"] == "queued"
        worker.execute_batch(checks.claim_batch())
        assert self._state(user, repo, second)["status"] == "passed"

    def test_an_unrelated_branch_queues_nothing(self, user, repo, agent, priced_coder):
        self._pull(user, repo, agent, priced_coder)
        with cursor() as conn:
            assert checks.after_push(conn, _repo_row(repo), ["refs/heads/elsewhere"]) == 0

    def test_a_failing_setup_errors_every_row(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        user.put(f"/api/repos/{repo['full_name']}/setup-cmd", json={"setup_cmd": "exit 5"})
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        with cursor() as conn:
            checks.after_push(conn, _repo_row(repo), [f"refs/heads/{pull['head_branch']}"])
        worker.execute_batch(checks.claim_batch())
        state = self._state(user, repo, pull)
        assert state["status"] == "error"
        assert "setup" in state["checks"][0]["output"]

    def test_the_command_never_comes_back_out(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        with cursor() as conn:
            checks.after_push(conn, _repo_row(repo), [f"refs/heads/{pull['head_branch']}"])
        state = self._state(user, repo, pull)
        assert "command" not in state["checks"][0]

    def test_the_server_page_counts_them(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        with cursor() as conn:
            checks.after_push(conn, _repo_row(repo), [f"refs/heads/{pull['head_branch']}"])
        assert user.get("/api/server/worker").json()["queued_checks"] == 1

    def test_a_restart_closes_a_running_batch(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        with cursor() as conn:
            checks.after_push(conn, _repo_row(repo), [f"refs/heads/{pull['head_branch']}"])
        checks.claim_batch()
        worker.reconcile_orphans()
        assert self._state(user, repo, pull)["status"] == "error"
