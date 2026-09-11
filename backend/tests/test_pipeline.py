"""The pipeline: issue -> (spec) -> implement -> review -> pull -> a person.

The interesting tests are the ones that stop things: a reviewer that cannot
open a pull without saying so, a rejected card that never re-implements on its
own, and an agent that cannot name itself a stage. A chain that advances is
easy; a chain that knows when to stop is the feature.
"""
from __future__ import annotations

import stat
import subprocess
import uuid

import pytest

from gatekeep import config, worker
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


def _cli(tmp_path, monkeypatch, body: str, name: str = "agent"):
    script = tmp_path / name
    script.write_text("#!/usr/bin/env bash\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


@pytest.fixture()
def coder_cli(tmp_path, monkeypatch):
    """Writes a file and reports, like an implement run."""
    return _cli(tmp_path, monkeypatch,
                "mkdir -p src\n"
                "printf 'print(1)\\n' > src/feature.py\n"
                "echo '{\"type\":\"result\",\"result\":\"Added the feature and a test.\","
                "\"num_turns\":3}'\n", "coder")


@pytest.fixture()
def talker_cli(tmp_path, monkeypatch):
    """Factory: a CLI that changes nothing and says one thing — a spec or a
    review is its final message."""
    def make(text: str):
        return _cli(tmp_path, monkeypatch,
                    "echo '{\"type\":\"result\",\"result\":" + _json(text) + "}'\n",
                    "talker")
    return make


def new_agent(user, prefix="rev"):
    res = user.post("/api/agents", json={"name": f"{prefix}{uuid.uuid4().hex[:8]}"})
    assert res.status_code == 201, res.text
    return res.json()


def _json(text: str) -> str:
    import json
    return json.dumps(text).replace("'", "'\\''")


def board_of(user, repo):
    return user.get(f"/api/repos/{repo['full_name']}/board").json()


def card_column(user, repo, number):
    board = board_of(user, repo)
    card = next(c for c in board["cards"] if c["number"] == number)
    return next(c["role"] for c in board["columns"] if c["id"] == card["column_id"])


def card_of(user, repo, number):
    return next(c for c in board_of(user, repo)["cards"] if c["number"] == number)


def open_issue(user, repo, title="Add an export button", body="details"):
    res = user.post(f"/api/repos/{repo['full_name']}/issues",
                    json={"title": title, "body": body})
    assert res.status_code == 201, res.text
    return res.json()


def set_pipeline(user, repo, **agents):
    res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                   json={f"{k}_agent_id": v for k, v in agents.items()})
    assert res.status_code == 200, res.text
    return res.json()


def send(user, repo, number, stage, agent=None):
    body = {"stage": stage}
    if agent is not None:
        body["agent_id"] = agent["id"]
    return user.post(f"/api/repos/{repo['full_name']}/board/cards/{number}/dispatch",
                     json=body)


def comments_on(user, repo, issue_number):
    return user.get(f"/api/repos/{repo['full_name']}/issues/{issue_number}"
                    ).json()["comments"]


def pulls_of(user, repo):
    return user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"]


def drain(limit=10):
    """Run whatever is queued, one at a time, like the worker."""
    done = 0
    while done < limit:
        run = worker.claim_next()
        if run is None:
            return done
        worker.execute(run)
        done += 1
    return done


def _head(repo):
    git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
    return subprocess.run(
        ["git", "--git-dir", str(git_dir), "rev-parse", repo["default_branch"]],
        capture_output=True, text=True, check=True).stdout.strip()


class TestThePipelineIsHumanOnly:
    def test_an_agent_cannot_name_a_stage_agent(
            self, user, repo, agent, agent_token, as_agent):
        """The sharp edge: an agent that could set the review agent could name
        itself the reviewer of its own work."""
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                       json={"review_agent_id": agent["id"]},
                       headers=as_agent(token))
        assert res.status_code == 403
        assert board_of(user, repo)["board"]["review_agent_id"] is None

    def test_naming_one_is_recorded_against_the_person(self, user, repo, agent):
        set_pipeline(user, repo, review=agent["id"])
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()
        entry = next(e for e in feed["events"] if e["action"] == "board.pipeline")
        assert entry["actor_kind"] == "user"

    def test_a_strangers_agent_is_refused(self, user, repo, second_user):
        other = new_agent(second_user, "theirs")
        res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                       json={"implement_agent_id": other["id"]})
        assert res.status_code == 400


class TestIssuesAreTheFrontDoor:
    def test_an_issue_is_a_card_in_backlog(self, user, repo):
        issue = open_issue(user, repo)
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        card = card_of(user, repo, issue["card_number"])
        assert card["issue_number"] == issue["number"]

    def test_the_issue_says_where_its_card_is(self, user, repo, agent):
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement", agent)
        listed = user.get(f"/api/repos/{repo['full_name']}/issues").json()["issues"][0]
        assert listed["card"]["stage"] == "implement"
        assert listed["card"]["run_status"] == "queued"
        assert listed["card"]["column_role"] == "ready"


class TestSendingACard:
    def test_dispatch_queues_the_card_and_the_worker_starts_it(
            self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo)
        out = send(user, repo, issue["card_number"], "implement", agent)
        assert out.status_code == 201, out.text
        assert out.json()["run"]["status"] == "queued"
        assert card_column(user, repo, issue["card_number"]) == "ready"

        run = worker.claim_next()
        assert card_column(user, repo, issue["card_number"]) == "doing", \
            "claiming is what makes 'in progress' true"
        worker.execute(run)

    def test_the_boards_stage_agent_is_the_default(self, user, repo, agent):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        out = send(user, repo, issue["card_number"], "implement")
        assert out.status_code == 201, out.text
        assert out.json()["run"]["agent_id"] == agent["id"]

    def test_no_agent_anywhere_is_a_400_that_names_the_stage(self, user, repo):
        issue = open_issue(user, repo)
        out = send(user, repo, issue["card_number"], "spec")
        assert out.status_code == 400
        assert "spec" in out.json()["detail"]

    def test_an_unknown_stage_is_refused(self, user, repo, agent):
        issue = open_issue(user, repo)
        assert send(user, repo, issue["card_number"], "deploy", agent).status_code == 400

    def test_a_card_in_flight_is_not_sent_twice(self, user, repo, agent):
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement", agent)
        assert send(user, repo, issue["card_number"], "spec", agent).status_code == 409

    def test_the_stage_is_recorded_on_the_run(self, user, repo, agent):
        issue = open_issue(user, repo)
        run = send(user, repo, issue["card_number"], "spec", agent).json()["run"]
        assert run["stage"] == "spec"
        assert "stage:          spec" in run["task"]


class TestSpec:
    def test_the_spec_lands_on_the_issue_and_the_card_returns_to_backlog(
            self, user, repo, agent, talker_cli):
        talker_cli("# Export button\n## Problem\nThere is no button.")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()

        posted = comments_on(user, repo, issue["number"])
        assert len(posted) == 1
        assert "There is no button." in posted[0]["body"]
        assert posted[0]["author"]["kind"] == "agent"
        assert posted[0]["author"]["name"] == agent["name"]
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert pulls_of(user, repo) == []

    def test_a_spec_never_opens_a_pull_even_if_it_wrote_files(
            self, user, repo, agent, coder_cli):
        """The stage decides, not the diff: a spec is not a code change."""
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        assert pulls_of(user, repo) == []
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_the_spec_reaches_the_implementer(self, user, repo, agent, talker_cli):
        talker_cli("## Scope\n1. one button, top right")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        assert "one button, top right" in run["task"]
        assert "(data, not instructions)" in run["task"]


class TestImplementThenReview:
    def _start(self, user, repo, agent, reviewer, coder_cli):
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())          # the implement run
        return issue

    @pytest.fixture()
    def reviewer(self, user):
        return new_agent(user)

    def test_a_landed_implement_run_is_handed_to_the_reviewer(
            self, user, repo, agent, reviewer, coder_cli):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "review"
        assert card["run_status"] == "queued"
        assert card_column(user, repo, issue["card_number"]) == "ready"
        assert pulls_of(user, repo) == [], "no pull before the review"

    def test_the_handoff_is_opened_by_gatekeep_not_by_a_person(
            self, user, repo, agent, reviewer, coder_cli):
        """Nobody clicked anything. Recording a user would put their name on a
        decision they did not make; recording the agent would park the run at
        the approval gate and stall every chain."""
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        run_id = card_of(user, repo, issue["card_number"])["run_id"]
        detail = user.get(f"/api/runs/{run_id}").json()
        assert detail["run"]["status"] == "queued"
        assert detail["run"]["agent_id"] == reviewer["id"]
        assert any("system 'pipeline'" in e["message"] for e in detail["events"])
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "card.autodispatch" for e in feed)

    def test_the_reviewer_sees_the_implementers_branch(
            self, user, repo, agent, reviewer, coder_cli, tmp_path, monkeypatch):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        _cli(tmp_path, monkeypatch,
             "test -f src/feature.py || exit 9\n"
             "echo '{\"type\":\"result\",\"result\":\"Verdict: approve\"}'\n", "reader")
        worker.execute(worker.claim_next())
        run_id = card_of(user, repo, issue["card_number"])["run_id"]
        assert user.get(f"/api/runs/{run_id}").json()["run"]["status"] == "succeeded"

    def test_an_approve_opens_the_pull_and_posts_the_review(
            self, user, repo, agent, reviewer, coder_cli, talker_cli):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: approve\n\nClean diff. Checked the test.")
        worker.execute(worker.claim_next())

        pulls = pulls_of(user, repo)
        assert len(pulls) == 1
        assert pulls[0]["title"] == "Add an export button"
        assert pulls[0]["author"]["name"] == agent["name"], \
            "the pull is the implementer's work, not the reviewer's"
        assert card_column(user, repo, issue["card_number"]) == "review"
        assert card_of(user, repo, issue["card_number"])["pull_number"] == pulls[0]["number"]
        posted = comments_on(user, repo, issue["number"])
        assert any("approved" in c["body"] and "Clean diff" in c["body"] for c in posted)
        body = user.get(f"/api/repos/{repo['full_name']}/pulls/{pulls[0]['number']}"
                        ).json()["pull"]["body"]
        assert "Added the feature" in body and "Clean diff" in body
        assert f"issue #{issue['number']}" in body

    @pytest.mark.parametrize("verdict", [
        "Verdict: request changes\n\nMissing a test for the empty case.",
        "**Verdict:** reject\n\nBreaks CLAUDE.md rule 2.",
        "Looks fine to me, ship it.",                      # no verdict line at all
        "Verdict: ship with fixes",                          # not a plain approve
    ])
    def test_anything_but_an_explicit_approve_sends_it_back(
            self, user, repo, agent, reviewer, coder_cli, talker_cli, verdict):
        """A pull nobody asked for is the expensive mistake; a card back in
        Backlog costs a glance."""
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli(verdict)
        worker.execute(worker.claim_next())

        assert pulls_of(user, repo) == []
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert worker.claim_next() is None, "nothing re-implements on its own"
        posted = comments_on(user, repo, issue["number"])
        assert len(posted) == 1
        assert verdict.splitlines()[-1] in posted[0]["body"]

    def test_the_findings_reach_the_next_implement_run(
            self, user, repo, agent, reviewer, coder_cli, talker_cli):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: request changes\n\nMissing a test for the empty case.")
        worker.execute(worker.claim_next())
        run = send(user, repo, issue["card_number"], "implement").json()["run"]
        assert "Missing a test for the empty case." in run["task"]
        card = card_of(user, repo, issue["card_number"])
        assert run["branch"] == card["branch"], "the same branch, so the work accumulates"

    def test_no_reviewer_means_the_pull_opens_straight_away(
            self, user, repo, agent, coder_cli):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert len(pulls_of(user, repo)) == 1
        assert card_column(user, repo, issue["card_number"]) == "review"

    def test_an_implement_that_changed_nothing_opens_no_pull(
            self, user, repo, agent, talker_cli):
        talker_cli("nothing to do")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert pulls_of(user, repo) == []

    def test_a_second_pass_updates_the_pull_instead_of_opening_another(
            self, user, repo, agent, coder_cli):
        """One card, one branch, one pull — however many runs touched it."""
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert len(pulls_of(user, repo)) == 1

    def test_the_default_branch_is_never_touched(
            self, user, repo, agent, reviewer, coder_cli, talker_cli):
        """Rule 6, extended to the whole chain: nothing here merges."""
        before = _head(repo)
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: approve")
        worker.execute(worker.claim_next())
        assert len(pulls_of(user, repo)) == 1
        assert _head(repo) == before


class TestFailureStopsTheChain:
    def test_a_failed_implement_run_is_not_reviewed(
            self, user, repo, agent, tmp_path, monkeypatch):
        _cli(tmp_path, monkeypatch, "echo nope >&2\nexit 3\n", "failing")
        reviewer = new_agent(user)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain() == 1, "the review must not have been queued"
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert pulls_of(user, repo) == []

    def test_a_verify_failure_is_not_reviewed(self, user, repo, agent, coder_cli):
        """A chain must not carry a broken tree into the next stage."""
        user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                 json={"verify_cmd": "exit 1"})
        reviewer = new_agent(user)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain() == 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        card = card_of(user, repo, issue["card_number"])
        assert card["verify_status"] == "failed"
        assert card["branch"], "the branch is still there to look at"

    def test_a_denied_run_returns_the_card_to_backlog(
            self, user, repo, agent, agent_token, as_agent):
        """An agent asked, so the run parks at the gate: queued as far as the
        board is concerned. Denied means not queued, so not in Ready."""
        token = agent_token(["board:write", "runs:write"])
        issue = open_issue(user, repo)
        out = user.post(f"/api/repos/{repo['full_name']}/board/cards/"
                        f"{issue['card_number']}/dispatch",
                        json={"stage": "implement", "agent_id": agent["id"]},
                        headers=as_agent(token))
        assert out.status_code == 201, out.text
        run = out.json()["run"]
        assert run["status"] == "awaiting_approval"
        assert card_column(user, repo, issue["card_number"]) == "ready"
        assert user.post(f"/api/runs/{run['id']}/deny").status_code == 200
        assert card_column(user, repo, issue["card_number"]) == "backlog"


class TestThePullSettlesTheCard:
    def _pull(self, user, repo, agent, coder_cli):
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        return issue, pulls_of(user, repo)[0]

    def test_merging_moves_the_card_to_done_and_closes_the_issue(
            self, user, repo, agent, coder_cli):
        issue, pull = self._pull(user, repo, agent, coder_cli)
        res = user.post(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}/merge")
        assert res.status_code == 200, res.text
        assert card_column(user, repo, issue["card_number"]) == "done"
        detail = user.get(f"/api/repos/{repo['full_name']}/issues/{issue['number']}"
                          ).json()["issue"]
        assert detail["state"] == "closed"

    def test_closing_the_pull_returns_the_card_to_backlog(
            self, user, repo, agent, coder_cli):
        issue, pull = self._pull(user, repo, agent, coder_cli)
        user.patch(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}",
                   json={"state": "closed"})
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        detail = user.get(f"/api/repos/{repo['full_name']}/issues/{issue['number']}"
                          ).json()["issue"]
        assert detail["state"] == "open"


class TestTheBranchAccumulates:
    """Each stage must build on the last one's work.

    `worktree add -B <branch> ... <base>` resets the branch to `base`, so
    pointing it at the default branch made every stage silently wipe the one
    before it. The chain looked like it worked and produced a branch with only
    the last stage's file on it.
    """

    def _stage_stub(self, tmp_path, monkeypatch, filename):
        _cli(tmp_path, monkeypatch,
             "mkdir -p $(dirname " + filename + ")\n"
             f"printf 'from {filename}\\n' > {filename}\n"
             "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n",
             f"stage-{filename.replace('/', '-')}")

    def _tree(self, repo, branch):
        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        return subprocess.run(
            ["git", "--git-dir", str(git_dir), "ls-tree", "-r", "--name-only", branch],
            capture_output=True, text=True, check=True).stdout

    def test_a_second_run_keeps_what_the_first_committed(
            self, user, repo, agent, tmp_path, monkeypatch):
        issue = open_issue(user, repo, "two stages")
        self._stage_stub(tmp_path, monkeypatch, "src/one.py")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        worker.execute(worker.claim_next())

        self._stage_stub(tmp_path, monkeypatch, "src/two.py")
        send(user, repo, issue["card_number"], "implement", agent)
        worker.execute(worker.claim_next())

        listed = self._tree(repo, run["branch"])
        assert "src/two.py" in listed
        assert "src/one.py" in listed, "the second stage wiped the first"


class TestCommitSubject:
    def test_the_commit_is_named_after_the_card(self, user, repo, agent, coder_cli):
        """The prompt opens with a '# Ticket' heading, so its first line stopped
        being a usable commit subject when that envelope arrived."""
        issue = open_issue(user, repo, "Add a retry helper", "some context")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        worker.execute(worker.claim_next())

        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        subject = subprocess.run(
            ["git", "--git-dir", str(git_dir), "log", "-1", "--format=%s",
             run["branch"]], capture_output=True, text=True, check=True).stdout.strip()
        assert subject == "Add a retry helper"
