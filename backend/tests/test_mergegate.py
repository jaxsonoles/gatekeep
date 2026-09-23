"""The merge gate, dry run.

Every test here ends with the default branch where it started: in dry run
the gate writes decision rows and nothing else. What is pinned is the
decision itself, hold on each missing input, human on risk, and the one
combination that would merge if the gate were live, and the scope that
merging now needs.
"""
from __future__ import annotations

import json

import pytest

from gatekeep import config, gitcmd, mergegate, worker
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor, set_setting

from test_evidence import _git_dir, _push, _rows, _verify, priced_coder  # noqa: F401
from test_pipeline import (_cli, _head, card_of, drain, new_agent, open_issue, pulls_of,
                           send, set_pipeline)
from test_risk import talker_cli  # noqa: F401


@pytest.fixture(autouse=True)
def quiet_queue(client):
    """The sweep is instance-wide, so a pull another test file left open
    would be decided here too. Closed first, so a count is this test's."""
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
        conn.execute("UPDATE pulls SET state='closed' WHERE state='open'")
        set_setting(conn, mergegate.SETTING_MODE, "")
    yield


def _repo_row(repo):
    with cursor() as conn:
        return conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo["id"],)).fetchone()


def _pull_row(repo, number):
    with cursor() as conn:
        return conn.execute("SELECT * FROM pulls WHERE repo_id=? AND number=?",
                            (repo["id"], number)).fetchone()


def _decisions(pull_id):
    with cursor() as conn:
        return conn.execute("SELECT * FROM merge_decisions WHERE pull_id=? ORDER BY id",
                            (pull_id,)).fetchall()


def _policy(user, repo, **flags):
    res = user.put(f"/api/repos/{repo['full_name']}/agent-policy", json=flags)
    assert res.status_code == 200, res.text


def _land(user, repo, agent, talker_cli, verdict="Verdict: approve"):
    """An implement that lands prose only, reviewed and approved: the one
    shape that is low risk and fully ready."""
    _verify(user, repo, "true")
    reviewer = new_agent(user)
    set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
    issue = open_issue(user, repo)
    send(user, repo, issue["card_number"], "implement")
    worker.execute(worker.claim_next())
    talker_cli(verdict)
    worker.execute(worker.claim_next())
    return issue, pulls_of(user, repo)[0]


class TestDryRunWritesOnlyRows:
    def test_a_ready_low_risk_pull_is_held_in_dry_run(
            self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        before = _head(repo)
        issue, pull = _land(user, repo, agent, talker_cli)
        rows = _decisions(pull["id"])
        assert len(rows) == 1, "the gate looked once, when the pull opened"
        row = rows[0]
        assert row["decision"] == "hold" and row["mode"] == "dry_run"
        assert "dry run" in json.loads(row["reasons"])[0]
        assert row["risk_level"] == "low"
        assert all(json.loads(row["readiness"]).values())
        assert row["head_sha"] == gitcmd.resolve(_git_dir(repo), pull["head_branch"])
        assert _head(repo) == before, "nothing moved"
        assert pull["state"] == "open"
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert not any(e["action"] == "pull.merge" for e in feed)
        review_id = card_of(user, repo, issue["card_number"])["run_id"]
        events = user.get(f"/api/runs/{review_id}").json()["events"]
        assert any("merge gate: hold" in e["message"] for e in events)

    def test_the_same_answer_twice_writes_one_row(
            self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        mergegate.sweep()
        user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}")
        assert len(_decisions(pull["id"])) == 1

    def test_a_changed_answer_is_a_new_row(self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        _push(repo, pull["head_branch"], "docs/more.md", "more\n")
        mergegate.sweep()
        rows = _decisions(pull["id"])
        assert len(rows) == 2 and rows[-1]["decision"] == "hold"
        assert "stale" in " ".join(json.loads(rows[-1]["reasons"]))

    def test_the_page_carries_the_newest_decision(
            self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        page = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()
        assert page["gate"]["decision"] == "hold" and page["gate"]["mode"] == "dry_run"
        assert page["gate"]["id"] == _decisions(pull["id"])[-1]["id"]


class TestHoldOnEachMissingInput:
    def _decide(self, repo, pull, **kw):
        with cursor() as conn:
            return mergegate.decide(conn, _repo_row(repo), _pull_row(repo, pull["number"]), **kw)

    def test_no_check(self, user, repo, agent, priced_coder):
        _policy(user, repo, auto_merge=True)
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and "not been checked" in " ".join(d.reasons)

    def test_no_approval(self, user, repo, agent, priced_coder):
        _policy(user, repo, auto_merge=True)
        _verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and "no landed review" in " ".join(d.reasons)
        assert d.readiness["check_passed"] and not d.readiness["approved"]

    def test_a_blocking_finding(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _, pull = _land(user, repo, agent, talker_cli,
                        "Verdict: approve\n\n- [data] block src/passes.txt:1 wrong")
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and "blocking finding" in " ".join(d.reasons)

    def test_a_moved_base(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _, pull = _land(user, repo, agent, talker_cli)
        _push(repo, repo["default_branch"], "README.md", "moved\n")
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and "behind the base" in " ".join(d.reasons)

    def test_unclassified_risk(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _push(repo, repo["default_branch"], ".gatekeep/risk.toml", "= = nope")
        _, pull = _land(user, repo, agent, talker_cli)
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and d.risk_level == "unclassified"

    def test_auto_merge_off(self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "hold" and "auto merge is off" in d.reasons[0]

    def test_dry_run(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _, pull = _land(user, repo, agent, talker_cli)
        d = self._decide(repo, pull)
        assert d.decision == "hold" and "dry run" in d.reasons[0]

    def test_everything_on_would_merge(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _, pull = _land(user, repo, agent, talker_cli)
        d = self._decide(repo, pull, mode_now="live")
        assert d.decision == "merge"
        assert d.risk_level == "low" and all(d.readiness.values())


class TestHumanOnRisk:
    def test_code_is_a_persons_to_merge(self, user, repo, agent, tmp_path, monkeypatch,
                                        talker_cli):
        _policy(user, repo, auto_merge=True)
        _cli(tmp_path, monkeypatch, "mkdir -p src\necho 'x=1' > src/x.py\n"
             "echo '{\"type\":\"result\",\"result\":\"code\"}'\n", "coder")
        _, pull = _land(user, repo, agent, talker_cli)
        with cursor() as conn:
            d = mergegate.decide(conn, _repo_row(repo), _pull_row(repo, pull["number"]),
                                 mode_now="live")
        assert d.decision == "human" and d.risk_level == "medium"

    def test_a_path_outside_the_auto_merge_globs_is_a_persons(
            self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _push(repo, repo["default_branch"], ".gatekeep/risk.toml",
              '[auto_merge]\nglobs = ["docs/**"]\n')
        _, pull = _land(user, repo, agent, talker_cli)         # writes src/passes.txt
        with cursor() as conn:
            d = mergegate.decide(conn, _repo_row(repo), _pull_row(repo, pull["number"]),
                                 mode_now="live")
        assert d.decision == "human" and "outside the auto-merge globs" in d.reasons[0]


class TestTheServerAndTheOverride:
    def test_the_server_lists_decisions_and_the_mode(
            self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        state = user.get("/api/server/merge-gate").json()
        assert state["mode"] == "dry_run"
        assert state["max_per_sweep"] == config.MERGE_GATE_MAX
        assert any(d["pull_number"] == pull["number"] and d["repo"] == repo["full_name"]
                   for d in state["decisions"])

    def test_the_listing_is_an_admins(self, second_user):
        assert second_user.get("/api/server/merge-gate").status_code == 403

    def test_a_person_merging_over_a_hold_is_recorded_as_such(
            self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        decision = _decisions(pull["id"])[-1]
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "merge"})
        assert res.status_code == 200, res.text
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        merged = next(e for e in feed if e["action"] == "pull.merge")
        assert f"over gate decision #{decision['id']} (hold)" in merged["detail"]

    def test_closing_over_a_decision_is_recorded_too(
            self, user, repo, agent, priced_coder, talker_cli):
        _, pull = _land(user, repo, agent, talker_cli)
        decision = _decisions(pull["id"])[-1]
        user.patch(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}",
                   json={"state": "closed"})
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        closed = next(e for e in feed if e["action"] == "pull.closed")
        assert f"#{decision['id']}" in closed["detail"]


class TestAutoMergeIsHumanOnly:
    def test_the_owner_sets_it_and_it_is_audited(self, user, repo):
        _policy(user, repo, auto_merge=True)
        got = user.get(f"/api/repos/{repo['full_name']}").json()
        assert got["auto_merge"] is True
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "repo.agent_policy" and "auto_merge on" in e["detail"]
                   for e in feed)

    def test_an_agent_cannot(self, user, repo, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                       json={"auto_merge": True}, headers=as_agent(token))
        assert res.status_code == 403
        assert user.get(f"/api/repos/{repo['full_name']}").json()["auto_merge"] is False

    def test_not_through_the_general_patch(self, user, repo):
        user.patch(f"/api/repos/{repo['full_name']}", json={"auto_merge": True})
        assert user.get(f"/api/repos/{repo['full_name']}").json()["auto_merge"] is False


class TestMergingIsItsOwnScope:
    def _pull(self, user, repo, agent, priced_coder):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        return pulls_of(user, repo)[0]

    def test_repo_write_and_pulls_write_no_longer_merge(
            self, user, repo, agent, priced_coder, agent_token, as_agent):
        pull = self._pull(user, repo, agent, priced_coder)
        before = _head(repo)
        token = agent_token(["repo:read", "repo:write", "pulls:write"])
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "merge"}, headers=as_agent(token))
        assert res.status_code == 403
        assert "pulls:merge" in res.json()["detail"]
        assert _head(repo) == before

    def test_pulls_merge_does(self, user, repo, agent, priced_coder, agent_token, as_agent):
        pull = self._pull(user, repo, agent, priced_coder)
        token = agent_token(["repo:read", "pulls:merge"])
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge",
                        json={"method": "merge"}, headers=as_agent(token))
        assert res.status_code == 200, res.text

    def test_the_scope_exists_and_is_mintable(self, user, agent, agent_token):
        assert "pulls:merge" in ALL_SCOPES
        assert agent_token(["pulls:merge"])
