"""Evidence: a check bound to a commit, and a run's bundle read from rows.

The thing under test is that "the check passed" is a fact about a head SHA,
not about a run. A pull whose branch moved after its check reads as stale,
not as passed; a run's evidence page reads the newest batch on the tip the
run left; and a card's spend is a sum over its runs, with a budget a person
can put on it.
"""
from __future__ import annotations

import pytest

from gatekeep import config, gitcmd, worker
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor

from test_pipeline import (_cli, board_of, card_of, comments_on, drain, open_issue,
                           pulls_of, send, set_pipeline)


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


@pytest.fixture()
def priced_coder(tmp_path, monkeypatch):
    """A coder that reports a cost, so spend has something to sum."""
    return _cli(tmp_path, monkeypatch,
                "mkdir -p src\n"
                "echo pass >> src/passes.txt\n"
                "echo '{\"type\":\"result\",\"result\":\"Added a line.\","
                "\"num_turns\":2,\"total_cost_usd\":0.5}'\n", "priced")


def _verify(user, repo, command):
    res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                   json={"verify_cmd": command})
    assert res.status_code == 200, res.text


def _git_dir(repo):
    return config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"


def _push(repo, branch, path, text):
    """A commit landing on a branch from outside gatekeep, the way a person's
    push does."""
    gd = _git_dir(repo)
    parent = gitcmd.resolve(gd, branch)
    return gitcmd.commit_files(gd, branch, {path: text}, "Someone", "s@x", "push",
                               parent=parent)


def _rows(repo_id):
    with cursor() as conn:
        return conn.execute("SELECT * FROM checks WHERE repo_id=? ORDER BY id",
                            (repo_id,)).fetchall()


class TestACheckIsARow:
    def test_a_verify_writes_one_bound_to_the_head(self, user, repo, agent, priced_coder):
        _verify(user, repo, "echo hello-from-the-check && test -f src/passes.txt")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        rows = _rows(repo["id"])
        assert len(rows) == 1
        row = rows[0]
        run = user.get(f"/api/runs/{row['run_id']}").json()["run"]
        assert row["status"] == "passed" and row["exit_code"] == 0
        assert row["head_sha"] == run["head_sha"] != ""
        assert row["base_sha"] == gitcmd.resolve(_git_dir(repo), repo["default_branch"])
        assert row["kind"] == "verify" and row["batch"] == f"run-{run['id']}"
        assert "hello-from-the-check" in row["output"]

    def test_a_failed_check_is_a_failed_row(self, user, repo, agent, priced_coder):
        _verify(user, repo, "echo nope; exit 3")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        row = _rows(repo["id"])[0]
        assert row["status"] == "failed" and row["exit_code"] == 3
        assert "nope" in row["output"]

    def test_no_verify_command_writes_no_row(self, user, repo, agent, priced_coder):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert _rows(repo["id"]) == []


class TestThePullReadsTheTip:
    def _pull(self, user, repo, agent, priced_coder):
        _verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        return issue, pull

    def _state(self, user, repo, pull):
        return user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["check"]

    def test_passed_on_the_head_it_left(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        state = self._state(user, repo, pull)
        assert state["status"] == "passed"
        assert state["head_sha"] == gitcmd.resolve(_git_dir(repo), pull["head_branch"])
        assert state["checks"][0]["name"] == "verify"
        assert state["run_id"]

    def test_a_push_to_the_branch_makes_it_stale(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        state = self._state(user, repo, pull)
        assert state["status"] == "stale"
        assert state["checks"] == [], "no batch on the new tip"

    def test_a_base_that_moved_makes_it_stale(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        _push(repo, repo["default_branch"], "README.md", "moved on\n")
        state = self._state(user, repo, pull)
        assert state["status"] == "stale" and state["stale_base"]

    def test_the_body_links_the_evidence_and_pastes_no_verdict(
            self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        body = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["pull"]["body"]
        assert "/runs/" in body and "evidence" in body
        assert "check passed" not in body

    def test_the_output_is_the_owners_alone(self, user, repo, agent, priced_coder,
                                            agent_token, as_agent):
        _verify(user, repo, "echo secret-path-here")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        mine = self._state(user, repo, pull)
        assert "secret-path-here" in mine["checks"][0]["output"]
        token = agent_token(list(ALL_SCOPES))
        theirs = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}",
                          headers=as_agent(token)).json()["check"]
        assert theirs["status"] == "passed"
        assert theirs["checks"][0]["output"] == ""


class TestEvidence:
    def test_a_run_has_a_bundle(self, user, repo, agent, priced_coder):
        _verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        # A plan on the issue, so the bundle has the plan's own checks to show.
        user.post(f"/api/repos/{repo['full_name']}/issues/{issue['number']}/comments",
                  json={"body": "## Spec\n\nDo it.\n\n## Done when\n- the line is there\n"
                                "\n## Checks\n- cat src/passes.txt\n"})
        send(user, repo, issue["card_number"], "implement")
        drain()
        run_id = card_of(user, repo, issue["card_number"])["run_id"]
        ev = user.get(f"/api/runs/{run_id}/evidence").json()
        assert ev["run_id"] == run_id and ev["status"] == "succeeded"
        assert ev["check"]["status"] == "passed"
        assert ev["check"]["checks"][0]["head_sha"] == ev["head_sha"]
        assert ev["diff"]["stats"]["files"] == 1
        assert ev["diff"]["files"][0]["path"] == "src/passes.txt"
        assert ev["card"]["spent_usd"] == pytest.approx(0.5)
        assert ev["card"]["runs"] == 1
        assert ev["card"]["passes"] == config.LOOP_PASSES
        assert ev["plan_checks"] == ["cat src/passes.txt"]
        assert ev["plan_done_when"] == ["the line is there"]
        assert ev["pull_number"] == pulls_of(user, repo)[0]["number"]

    def test_it_is_the_owners(self, user, repo, agent, priced_coder, second_user):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        run_id = card_of(user, repo, issue["card_number"])["run_id"]
        assert second_user.get(f"/api/runs/{run_id}/evidence").status_code == 404

    def test_a_run_with_no_head_has_an_empty_check(self, user, repo, agent, tmp_path,
                                                   monkeypatch):
        _cli(tmp_path, monkeypatch, "echo nope >&2\nexit 3\n", "failing")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        run_id = card_of(user, repo, issue["card_number"])["run_id"]
        ev = user.get(f"/api/runs/{run_id}/evidence").json()
        assert ev["status"] == "failed"
        assert ev["check"] == {"status": "none", "checks": [], "endpoints": "none"}


class TestTheCardBudget:
    def _card_path(self, repo, number):
        return f"/api/repos/{repo['full_name']}/board/cards/{number}"

    def test_spend_sums_the_cards_runs(self, user, repo, agent, priced_coder):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        n = issue["card_number"]
        send(user, repo, n, "implement"); drain()
        send(user, repo, n, "implement"); drain()
        run_id = card_of(user, repo, n)["run_id"]
        ev = user.get(f"/api/runs/{run_id}/evidence").json()
        assert ev["card"]["spent_usd"] == pytest.approx(1.0)
        assert ev["card"]["runs"] == 2

    def test_a_spent_card_budget_refuses_the_next_dispatch(
            self, user, repo, agent, priced_coder):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        n = issue["card_number"]
        res = user.patch(self._card_path(repo, n), json={"budget_usd": 0.75})
        assert res.status_code == 200 and res.json()["budget_usd"] == 0.75
        send(user, repo, n, "implement"); drain()          # $0.50 so far
        assert send(user, repo, n, "implement").status_code == 201
        drain()                                              # $1.00
        res = send(user, repo, n, "implement")
        assert res.status_code == 409
        assert "budget" in res.json()["detail"]
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "card.budget" and "$0.75" in e["detail"] for e in feed)

    def test_the_loop_stops_at_it_too(self, user, repo, agent, priced_coder, tmp_path,
                                      monkeypatch):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy", json={"auto_loop": True})
        _verify(user, repo, "false")                         # every pass fails its check
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        n = issue["card_number"]
        user.patch(self._card_path(repo, n), json={"budget_usd": 0.6})
        send(user, repo, n, "implement")
        drain()
        # One press, one automatic pass: the second pass costs past the budget
        # and the card waits instead of spending its remaining passes.
        assert card_of(user, repo, n)["run_status"] == "failed"
        assert worker.claim_next() is None
        runs = user.get(f"/api/runs?repo_id={repo['id']}").json()["runs"]
        assert len([r for r in runs if r["card_id"] == card_of(user, repo, n)["id"]]) == 2

    def test_only_a_person_sets_it(self, user, repo, agent, agent_token, as_agent):
        issue = open_issue(user, repo)
        token = agent_token(list(ALL_SCOPES))
        res = user.patch(self._card_path(repo, issue["card_number"]),
                         json={"budget_usd": 3}, headers=as_agent(token))
        assert res.status_code == 403
        assert card_of(user, repo, issue["card_number"])["budget_usd"] == 0

    def test_the_issue_page_still_sums(self, user, repo, agent, priced_coder):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement"); drain()
        listed = user.get(f"/api/repos/{repo['full_name']}/issues").json()["issues"][0]
        assert listed["card"]["card_cost_usd"] == pytest.approx(0.5)
        assert board_of(user, repo)["cards"][0]["budget_usd"] == 0
        assert comments_on(user, repo, issue["number"]) == []
