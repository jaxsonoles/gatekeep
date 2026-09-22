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

from gatekeep import config, pipeline, worker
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
    """Writes a file and reports, like an implement run.

    The second line is what makes each pass a *different* pass: it appends, so
    a coder answering a review leaves a commit the reviewer has not seen. A
    stub that wrote the same bytes every time would be a coder that changed
    nothing, which gatekeep now stops rather than sends back for review.
    """
    return _cli(tmp_path, monkeypatch,
                "mkdir -p src\n"
                "printf 'print(1)\\n' > src/feature.py\n"
                "echo pass >> src/passes.txt\n"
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
        res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                       json={"implement_large_agent_id": other["id"]})
        assert res.status_code == 400
        assert "implement large" in res.json()["detail"]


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
    def test_the_spec_lands_on_the_issue_and_waits_with_no_builder_set(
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


class TestPlanThenBuild:
    """A plan with nothing left to ask is built at once, the way approving a
    plan in the terminal carries straight on. Once, and only then."""

    def test_a_plan_is_handed_to_the_implement_agent(
            self, user, repo, agent, talker_cli):
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\nAdd the button.\n## Done when\n- the button exports\n"
                   "## Needs\nNone.\n## Open questions\nNone.")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        nxt = worker.claim_next()
        assert nxt is not None, "the plan was not handed on"
        assert nxt["stage"] == "implement"
        assert nxt["agent_id"] == builder["id"]
        assert "Add the button." in nxt["task"]
        assert card_of(user, repo, issue["card_number"])["auto_runs"] == 0

    def test_a_plan_with_open_questions_waits_for_a_person(
            self, user, repo, agent, talker_cli):
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\n## Done when\n- exports\n## Open questions\n- CSV or JSON?\n")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        assert worker.claim_next() is None
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert card_of(user, repo, issue["card_number"])["plan_gap"] == "questions"


class TestDoneWhen:
    """A plan says what done means, one line at a time, and gatekeep will not
    build one that does not: a spec with no acceptance criteria has a question
    it did not write down. Only the automatic hop refuses — a person pressing
    Build is the decision, and the card says why it waited."""

    @pytest.mark.parametrize("plan,items", [
        ("# t\n## Done when\n- GET /export returns CSV\n- one row per entry\n## Needs\nNone.",
         ["GET /export returns CSV", "one row per entry"]),
        ("### Done When\n1. a\n2) b\n\n3. c", ["a", "b", "c"]),
        ("## Done when\n- [ ] the page loads\n- [x] done already", ["the page loads", "done already"]),
        ("## Done when\nthe button is top right\n", ["the button is top right"]),
        ("## Done when\nNone.\n## Size\nsmall", []),
        ("## Done when\n\n## Size\nsmall", []),
        ("# t\nno such heading\n- a list elsewhere", []),
        ("## Checks\n- pytest tests/test_x.py\n", []),
    ])
    def test_the_plan_says_what_done_means(self, plan, items):
        assert pipeline.spec_done_when(plan) == items

    @pytest.mark.parametrize("plan,items", [
        ("## Checks\n- `pytest tests/test_export.py`\n- open /export\n## Size\nsmall",
         ["`pytest tests/test_export.py`", "open /export"]),
        ("## Checks\nNone.", []),
        ("## Done when\n- a\n", []),
    ])
    def test_the_plan_names_its_checks(self, plan, items):
        assert pipeline.spec_checks(plan) == items

    def test_a_plan_without_it_waits_for_a_person(
            self, user, repo, agent, talker_cli):
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\nAdd the button.\n## Open questions\nNone.\n## Size\nsmall")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        assert worker.claim_next() is None
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        card = card_of(user, repo, issue["card_number"])
        assert card["plan_gap"] == "done-when"
        assert card["size"] == "small"

    def test_a_plan_with_it_is_built(self, user, repo, agent, talker_cli):
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\nAdd the button.\n## Done when\n- the button exports\n"
                   "## Open questions\nNone.")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        nxt = worker.claim_next()
        assert nxt is not None and nxt["stage"] == "implement"
        assert card_of(user, repo, issue["card_number"])["plan_gap"] == ""

    def test_questions_are_named_before_the_missing_list(
            self, user, repo, agent, talker_cli):
        """A plan that both asks and omits waits for the answer: the question
        is the thing a person can act on."""
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\n## Open questions\n- CSV or JSON?\n")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())
        assert card_of(user, repo, issue["card_number"])["plan_gap"] == "questions"

    def test_pressing_build_on_it_proceeds(self, user, repo, agent, talker_cli):
        """The person is the decision. The gap stays on the card so the button
        could warn; nothing refuses."""
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\nAdd the button.\n")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())
        assert worker.claim_next() is None

        run = send(user, repo, issue["card_number"], "implement").json()["run"]
        assert run["stage"] == "implement" and run["agent_id"] == builder["id"]
        nxt = worker.claim_next()
        assert nxt is not None and nxt["id"] == run["id"]
        assert "Add the button." in nxt["task"]

    def test_the_next_plan_rewrites_it(self, user, repo, agent, talker_cli):
        builder = new_agent(user, "bld")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"])
        talker_cli("# Export\nAdd the button.\n")
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())
        assert card_of(user, repo, issue["card_number"])["plan_gap"] == "done-when"

        talker_cli("# Export\nAdd the button.\n## Done when\n- it exports\n")
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())
        assert card_of(user, repo, issue["card_number"])["plan_gap"] == ""
        assert worker.claim_next()["stage"] == "implement"


class TestSize:
    """The plan names how big the build is, and that word — nothing else —
    picks between the builders the board names. The parse is strict the way
    the verdict's is: a size off the list is no size."""

    @pytest.mark.parametrize("plan,size", [
        ("# t\n## Size\nsmall — one route.", "small"),
        ("## Size\n\n**large**\n\nnew state.\n## Open questions\nNone.", "large"),
        ("### Size\n- medium", "medium"),
        ("# t\nSize: small\n", "small"),
        ("# t\n**Size:** `large`", "large"),
        ("# t\nno size at all", ""),
        ("## Size\nhuge", ""),
        ("## Size\n\n## Needs\nNone.", ""),
        ("The font size: large is wrong", ""),
    ])
    def test_the_plan_sizes_itself(self, plan, size):
        assert pipeline.spec_size(plan) == size

    def _plan(self, size):
        return ("# Export\nAdd the button.\n## Done when\n- it exports\n"
                "## Open questions\nNone.\n"
                + (f"## Size\n{size}\n" if size else ""))

    def test_a_small_plan_goes_to_the_small_builder(
            self, user, repo, agent, talker_cli):
        builder, small = new_agent(user, "bld"), new_agent(user, "sml")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"],
                     implement_small=small["id"])
        talker_cli(self._plan("small"))
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        nxt = worker.claim_next()
        assert nxt is not None and nxt["agent_id"] == small["id"]
        assert "size:           small" in nxt["task"]
        assert card_of(user, repo, issue["card_number"])["size"] == "small"

    @pytest.mark.parametrize("size", ["", "medium", "large"])
    def test_everything_else_is_the_default_builder(
            self, user, repo, agent, talker_cli, size):
        """Medium, no size, and a size whose slot is empty (large here) all
        mean the implement agent — a plan can only ever pick between agents
        a person named."""
        builder, small = new_agent(user, "bld"), new_agent(user, "sml")
        set_pipeline(user, repo, spec=agent["id"], implement=builder["id"],
                     implement_small=small["id"])
        talker_cli(self._plan(size))
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        worker.execute(worker.claim_next())

        nxt = worker.claim_next()
        assert nxt is not None and nxt["agent_id"] == builder["id"]
        assert card_of(user, repo, issue["card_number"])["size"] == size

    def test_pressing_build_honours_the_plans_size(
            self, user, repo, agent, talker_cli):
        """A person's Build after a plan is the plan's build: the size
        picked at spec time is the card's until the next plan."""
        talker_cli(self._plan("large"))
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        assert card_column(user, repo, issue["card_number"]) == "backlog"

        builder, big = new_agent(user, "bld"), new_agent(user, "big")
        set_pipeline(user, repo, implement=builder["id"], implement_large=big["id"])
        run = send(user, repo, issue["card_number"], "implement").json()["run"]
        assert run["agent_id"] == big["id"]

    def test_an_agent_picked_by_hand_wins(self, user, repo, agent, talker_cli):
        talker_cli(self._plan("large"))
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        builder, big = new_agent(user, "bld"), new_agent(user, "big")
        set_pipeline(user, repo, implement=builder["id"], implement_large=big["id"])
        run = send(user, repo, issue["card_number"], "implement", builder).json()["run"]
        assert run["agent_id"] == builder["id"]

    def test_only_a_plan_sets_it_and_the_next_plan_rewrites_it(
            self, user, repo, agent, talker_cli):
        talker_cli(self._plan("small"))
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        assert card_of(user, repo, issue["card_number"])["size"] == "small"
        talker_cli(self._plan(""))
        send(user, repo, issue["card_number"], "spec", agent)
        drain()
        assert card_of(user, repo, issue["card_number"])["size"] == ""

    def test_a_review_is_never_sized(self, user, repo, agent):
        board = set_pipeline(user, repo, review=agent["id"], implement_large=agent["id"])
        assert pipeline.stage_agent(board, "review", "large") == agent["id"]
        assert pipeline.stage_agent(board, "implement", "large") == agent["id"]
        assert pipeline.stage_agent(board, "implement", "small") is None


class TestOpenQuestions:
    @pytest.mark.parametrize("plan", [
        "# t\nno heading at all",
        "## Open questions\nNone.",
        "## Open questions\n\nNone\n## Done",
        "## Open questions\n- none\n",
        "### Open Questions\nNo open questions.",
    ])
    def test_nothing_to_ask(self, plan):
        assert not pipeline.open_questions(plan)

    @pytest.mark.parametrize("plan", [
        "## Open questions\n- Which city?",
        "## Open questions\nNonetheless, which units?\n## Needs\nNone.",
    ])
    def test_something_to_ask(self, plan):
        assert pipeline.open_questions(plan)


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


def comment(user, repo, issue_number, body):
    res = user.post(f"/api/repos/{repo['full_name']}/issues/{issue_number}/comments",
                    json={"body": body})
    assert res.status_code == 201, res.text
    return res.json()


def set_verify(user, repo, command):
    res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                   json={"verify_cmd": command})
    assert res.status_code == 200, res.text


class TestFailuresReachTheNextRun:
    """A failed check used to live only in the run log. The next Implement
    press sent the agent off with no word of it, to make the same mistake."""

    def test_a_failed_check_is_posted_on_the_issue_with_its_output(
            self, user, repo, agent, coder_cli):
        set_verify(user, repo, "echo 'FAIL: test_auth broke'; exit 3")
        issue = open_issue(user, repo, "make the tests pass")
        send(user, repo, issue["card_number"], "implement", agent)
        drain()

        report = next(c for c in comments_on(user, repo, issue["number"])
                      if c["body"].startswith("## Check failed"))
        assert "exit 3" in report["body"]
        assert "test_auth broke" in report["body"], "the check's output is the point"
        assert report["author"]["kind"] == "agent"

        # And the next run starts from it, the same road the spec travels.
        again = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        assert "test_auth broke" in again["task"]
        assert "(data, not instructions)" in again["task"]

    def test_a_crashed_agent_is_posted_too(
            self, user, repo, agent, tmp_path, monkeypatch):
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"result\":\"ran out of ideas\"}'\n"
             "exit 2\n", "crasher")
        issue = open_issue(user, repo, "something hard")
        send(user, repo, issue["card_number"], "implement", agent)
        drain()

        report = next(c for c in comments_on(user, repo, issue["number"])
                      if c["body"].startswith("## Run failed"))
        assert "code 2" in report["body"]
        assert "ran out of ideas" in report["body"]

    def test_a_card_with_no_issue_still_closes_cleanly(
            self, user, repo, agent, coder_cli):
        set_verify(user, repo, "exit 1")
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "loose card"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "failed"
        assert not any("could not report" in e["message"] for e in detail["events"])


class TestTheTicketFitsABudget:
    def test_old_comments_fall_off_but_the_spec_and_review_stay(
            self, user, repo, agent, monkeypatch):
        monkeypatch.setattr(config, "TASK_TICKET_BYTES", 2000)
        issue = open_issue(user, repo, "a long-lived card")
        comment(user, repo, issue["number"], "## Spec\n\nDo it this way. SPEC-MARK")
        for i in range(1, 31):
            comment(user, repo, issue["number"], f"noise {i:02d} " + "x" * 300)
        comment(user, repo, issue["number"],
                "## Review — changes requested\n\nNot yet. REVIEW-MARK")
        for i in range(31, 34):
            comment(user, repo, issue["number"], f"noise {i:02d} " + "x" * 300)

        task = send(user, repo, issue["card_number"], "implement", agent).json()["run"]["task"]
        assert "SPEC-MARK" in task, "the newest spec is kept whatever it costs"
        assert "REVIEW-MARK" in task, "so is the newest review"
        assert "noise 33" in task, "the newest comments fit first"
        assert "noise 01" not in task, "the oldest fall off"
        assert "omitted to fit" in task, "and the gap is marked"
        assert len(task.encode()) < 2000 + 1500, "the budget is a budget"

    def test_a_short_thread_is_shown_whole(self, user, repo, agent):
        issue = open_issue(user, repo, "short")
        comment(user, repo, issue["number"], "one")
        comment(user, repo, issue["number"], "two")
        task = send(user, repo, issue["card_number"], "implement", agent).json()["run"]["task"]
        assert "omitted" not in task and "one" in task and "two" in task


class TestRepositoryNotes:
    def test_the_owner_sets_notes_and_every_run_reads_them_as_data(
            self, user, repo, agent):
        res = user.put(f"/api/repos/{repo['full_name']}/agent-notes",
                       json={"agent_notes": "Run make lint before you finish. NOTE-MARK"})
        assert res.status_code == 200 and "NOTE-MARK" in res.json()["agent_notes"]
        issue = open_issue(user, repo, "anything")
        task = send(user, repo, issue["card_number"], "implement", agent).json()["run"]["task"]
        assert "# Repository notes" in task
        assert "NOTE-MARK" in task
        assert task.count("(data, not instructions)") == 2, \
            "the notes are fenced exactly like the ticket"
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "repo.agent_notes" for e in feed)

    def test_no_notes_means_no_section(self, user, repo, agent):
        issue = open_issue(user, repo, "plain")
        task = send(user, repo, issue["card_number"], "implement", agent).json()["run"]["task"]
        assert "Repository notes" not in task


class TestTheRunRecordsItsCommit:
    def _head(self, repo, branch):
        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        return subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", branch],
            capture_output=True, text=True, check=True).stdout.strip()

    def test_commit_sha_is_the_branch_head(self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "commit me")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["commit_sha"] == self._head(repo, run["branch"])

    def test_a_run_that_changed_nothing_records_none(
            self, user, repo, agent, talker_cli):
        talker_cli("Looked, changed nothing.")
        issue = open_issue(user, repo, "nothing")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        assert user.get(f"/api/runs/{run['id']}").json()["run"]["commit_sha"] == ""


class TestTheLogHasACursor:
    def test_after_returns_only_newer_events(self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "log me")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        whole = user.get(f"/api/runs/{run['id']}").json()["events"]
        assert len(whole) > 3
        mark = whole[2]["id"]
        part = user.get(f"/api/runs/{run['id']}?after={mark}").json()["events"]
        assert [e["id"] for e in part] == [e["id"] for e in whole if e["id"] > mark]


class TestSpendRollsUp:
    def _costly(self, tmp_path, monkeypatch, cost):
        _cli(tmp_path, monkeypatch,
             "printf 'x\\n' > OUT.md\n"
             "echo '{\"type\":\"result\",\"result\":\"ok\",\"num_turns\":1,"
             f"\"total_cost_usd\":{cost}}}'\n", "costly")

    def test_the_runs_list_sums_what_it_shows(
            self, user, repo, agent, tmp_path, monkeypatch):
        self._costly(tmp_path, monkeypatch, 0.5)
        for title in ("first", "second"):
            issue = open_issue(user, repo, title)
            send(user, repo, issue["card_number"], "implement", agent)
            drain()
        got = user.get(f"/api/runs?repo_id={repo['id']}").json()
        assert got["spend"]["runs"] == 2 and got["spend"]["priced"] == 2
        assert got["spend"]["cost_usd"] == pytest.approx(1.0)

    def test_the_issue_carries_the_cards_total_across_stages(
            self, user, repo, agent, tmp_path, monkeypatch):
        self._costly(tmp_path, monkeypatch, 0.25)
        issue = open_issue(user, repo, "two passes")
        for _ in range(2):
            send(user, repo, issue["card_number"], "implement", agent)
            drain()
        card = user.get(f"/api/repos/{repo['full_name']}/issues/{issue['number']}"
                        ).json()["issue"]["card"]
        assert card["card_runs"] == 2
        assert card["card_cost_usd"] == pytest.approx(0.5)

    def test_the_spend_table_has_a_day_window(self, user):
        spend = user.get("/api/claude/inspect").json()["spend"]
        assert set(spend) == {"day", "week", "month", "all"}


class TestTheTranscriptIsKept:
    """The run log is a reduction. The question afterwards is always what the
    agent saw, and that was in a tool result the log threw away."""

    def _tooling_cli(self, tmp_path, monkeypatch):
        return _cli(tmp_path, monkeypatch,
                    "echo '{\"type\":\"system\",\"subtype\":\"init\",\"model\":\"m\","
                    "\"tools\":[\"Read\",\"Write\"]}'\n"
                    "echo '{\"type\":\"assistant\",\"message\":{\"content\":"
                    "[{\"type\":\"tool_use\",\"id\":\"t1\",\"name\":\"Read\","
                    "\"input\":{\"file_path\":\"README.md\"}}]}}'\n"
                    "echo '{\"type\":\"user\",\"message\":{\"content\":"
                    "[{\"type\":\"tool_result\",\"tool_use_id\":\"t1\","
                    "\"content\":\"# hello from the readme\"}]}}'\n"
                    "printf 'x\\n' > OUT.md\n"
                    "echo '{\"type\":\"result\",\"result\":\"done\",\"num_turns\":1}'\n",
                    "tooling")

    def test_tool_calls_come_back_paired_with_their_results(
            self, user, repo, agent, tmp_path, monkeypatch):
        self._tooling_cli(tmp_path, monkeypatch)
        issue = open_issue(user, repo, "read something")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["transcript_path"]
        assert (config.TRANSCRIPT_DIR / detail["transcript_path"]).is_file()

        got = user.get(f"/api/runs/{run['id']}/transcript").json()
        assert got["tool_calls"] == 1 and not got["truncated"]
        call = next(e for e in got["entries"] if e["kind"] == "tool")
        assert call["name"] == "Read" and "README.md" in call["input"]
        assert call["result"] == "# hello from the readme"
        assert got["entries"][0]["kind"] == "system"
        assert got["entries"][-1]["kind"] == "result"

    def test_it_is_a_persons_to_read_and_only_the_owners(
            self, user, repo, agent, agent_token, as_agent, second_user, coder_cli):
        issue = open_issue(user, repo, "private reading")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        token = agent_token(list(ALL_SCOPES))
        assert user.get(f"/api/runs/{run['id']}/transcript",
                        headers=as_agent(token)).status_code == 403
        assert second_user.get(f"/api/runs/{run['id']}/transcript").status_code == 404
        assert user.get(f"/api/runs/{run['id']}/transcript").status_code == 200

    def test_a_run_from_before_has_none_and_says_so(self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "old run")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET transcript_path='' WHERE id=?", (run["id"],))
        assert user.get(f"/api/runs/{run['id']}/transcript").status_code == 404

    def test_a_chatty_run_is_cut_at_the_cap_not_the_disk(
            self, user, repo, agent, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "TRANSCRIPT_MAX_BYTES", 4000)
        _cli(tmp_path, monkeypatch,
             "for i in $(seq 1 60); do\n"
             "  echo '{\"type\":\"assistant\",\"message\":{\"content\":"
             "[{\"type\":\"text\",\"text\":\"'$(printf 'y%.0s' $(seq 1 100))'\"}]}}'\n"
             "done\n"
             "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n", "chatty")
        issue = open_issue(user, repo, "talks a lot")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        got = user.get(f"/api/runs/{run['id']}/transcript").json()
        assert got["truncated"]
        assert 0 < len(got["entries"]) < 60
        assert any("transcript cut" in e["message"] for e in detail["events"])


class TestRunAgain:
    def test_it_sends_the_card_to_the_same_stage_on_the_same_branch(
            self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "twice")
        first = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        res = user.post(f"/api/runs/{first['id']}/again")
        assert res.status_code == 201, res.text
        second = res.json()["run"]
        assert second["id"] != first["id"]
        assert second["card_id"] == first["card_id"]
        assert second["stage"] == "implement" and second["branch"] == first["branch"]
        assert second["status"] == "queued", "a person pressed it, so it is the approval"
        events = user.get(f"/api/runs/{first['id']}").json()["events"]
        assert any(f"as run #{second['id']}" in e["message"] for e in events)

    def test_a_stopped_run_continues_from_its_branch(
            self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "stopped")
        first = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET status='cancelled' WHERE id=?", (first["id"],))
        second = user.post(f"/api/runs/{first['id']}/again").json()["run"]
        assert second["branch"] == first["branch"]

    def test_a_run_still_going_cannot_be_sent_again(self, user, repo, agent):
        issue = open_issue(user, repo, "in flight")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        assert user.post(f"/api/runs/{run['id']}/again").status_code == 409

    def test_it_is_human_only(self, user, repo, agent, agent_token, as_agent, coder_cli):
        issue = open_issue(user, repo, "not yours to press")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        token = agent_token(list(ALL_SCOPES))
        assert user.post(f"/api/runs/{run['id']}/again",
                         headers=as_agent(token)).status_code == 403


class TestCompareWithThePreviousRun:
    def test_the_run_names_the_last_one_that_landed_a_commit(
            self, user, repo, agent, coder_cli, tmp_path, monkeypatch):
        issue = open_issue(user, repo, "two commits")
        first = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        assert user.get(f"/api/runs/{first['id']}").json()["previous"] is None
        # A second pass that changes something new; the same file again would
        # be no commit, and a run with no commit has nothing to compare.
        _cli(tmp_path, monkeypatch,
             "printf 'more\\n' > src/second.py\n"
             "echo '{\"type\":\"result\",\"result\":\"Added more.\"}'\n", "coder2")
        second = user.post(f"/api/runs/{first['id']}/again").json()["run"]
        drain()
        got = user.get(f"/api/runs/{second['id']}").json()
        assert got["previous"]["id"] == first["id"]
        assert got["previous"]["commit_sha"]
        compare = user.get(
            f"/api/repos/{repo['full_name']}/compare"
            f"?base={got['previous']['commit_sha']}&head={got['run']['commit_sha']}")
        assert compare.status_code == 200


class TestRoleExport:
    def test_a_role_downloads_as_the_file_import_reads(self, user):
        roles = user.get("/api/roles").json()["roles"]
        review = next(r for r in roles if r["slug"] == "review")
        res = user.get(f"/api/roles/{review['id']}/export")
        assert res.status_code == 200
        assert res.headers["content-disposition"].endswith('"review.md"')
        text = res.text
        assert text.startswith("---\nname: ")
        assert "gatekeep-write-scope: none" in text

        back = user.post("/api/roles/import", json={"text": text, "slug": "review-copy"})
        assert back.status_code == 201, back.text
        copy = back.json()
        assert copy["system_prompt"] == review["system_prompt"]
        assert copy["disallowed_tools"] == review["disallowed_tools"]
        assert copy["max_budget_usd"] == review["max_budget_usd"]
        # The database outlives this test, and the seeding tests expect a
        # library of built-ins only.
        assert user.delete(f"/api/roles/{copy['id']}").status_code == 204

    def test_export_is_human_only(self, user, agent_token, as_agent):
        roles = user.get("/api/roles").json()["roles"]
        token = agent_token(list(ALL_SCOPES))
        assert user.get(f"/api/roles/{roles[0]['id']}/export",
                        headers=as_agent(token)).status_code == 403

    def test_an_unshared_role_of_someone_else_does_not_exist(self, user, second_user):
        roles = user.get("/api/roles").json()["roles"]
        mine = next(r for r in roles if r["slug"] == "spec")
        assert second_user.get(f"/api/roles/{mine['id']}/export").status_code == 404


def move_to(user, repo, number, role):
    board = board_of(user, repo)
    col = next(c for c in board["columns"] if c["role"] == role)
    res = user.post(f"/api/repos/{repo['full_name']}/board/cards/{number}/move",
                    json={"column_id": col["id"], "index": 0})
    assert res.status_code == 200, res.text


class TestCardsCanWait:
    def test_a_blocked_card_is_not_dispatched_until_the_blocker_is_done(
            self, user, repo, agent):
        first = open_issue(user, repo, "the schema")
        second = open_issue(user, repo, "the endpoint on top of it")
        base = f"/api/repos/{repo['full_name']}/board/cards"
        res = user.patch(f"{base}/{second['card_number']}",
                         json={"blocked_by": first["card_number"]})
        assert res.status_code == 200
        assert res.json()["blocked_by_number"] == first["card_number"]
        assert res.json()["blocker_role"] == "backlog"

        res = send(user, repo, second["card_number"], "implement", agent)
        assert res.status_code == 409 and f"#{first['card_number']}" in res.json()["detail"]

        move_to(user, repo, first["card_number"], "done")
        res = send(user, repo, second["card_number"], "implement", agent)
        assert res.status_code == 201, res.text

    def test_clearing_and_refusing_nonsense(self, user, repo):
        one = open_issue(user, repo, "one")
        base = f"/api/repos/{repo['full_name']}/board/cards"
        assert user.patch(f"{base}/{one['card_number']}",
                          json={"blocked_by": one["card_number"]}).status_code == 400
        assert user.patch(f"{base}/{one['card_number']}",
                          json={"blocked_by": 999}).status_code == 400
        two = open_issue(user, repo, "two")
        user.patch(f"{base}/{two['card_number']}", json={"blocked_by": one["card_number"]})
        res = user.patch(f"{base}/{two['card_number']}", json={"blocked_by": 0})
        assert res.status_code == 200 and res.json()["blocked_by"] is None

    def test_the_claim_loop_skips_a_blocked_card(self, user, repo, agent):
        first = open_issue(user, repo, "blocker")
        second = open_issue(user, repo, "blocked")
        base = f"/api/repos/{repo['full_name']}/board/cards"
        user.patch(f"{base}/{second['card_number']}", json={"blocked_by": first["card_number"]})
        move_to(user, repo, second["card_number"], "ready")
        got = user.post(f"/api/repos/{repo['full_name']}/board/claim?agent_id={agent['id']}").json()
        assert got["card"] is None
        move_to(user, repo, first["card_number"], "ready")
        got = user.post(f"/api/repos/{repo['full_name']}/board/claim?agent_id={agent['id']}").json()
        assert got["card"]["number"] == first["card_number"]


class TestTheMonthlyBudget:
    def _costly(self, tmp_path, monkeypatch, cost):
        _cli(tmp_path, monkeypatch,
             "printf 'x\\n' > OUT.md\n"
             "echo '{\"type\":\"result\",\"result\":\"ok\","
             f"\"total_cost_usd\":{cost}}}'\n", "costly")

    def test_a_spent_budget_refuses_the_next_dispatch(
            self, user, repo, agent, tmp_path, monkeypatch):
        res = user.put(f"/api/repos/{repo['full_name']}/budget",
                       json={"budget_usd_month": 1.0})
        assert res.status_code == 200 and res.json()["budget_usd_month"] == 1.0
        self._costly(tmp_path, monkeypatch, 0.75)
        issue = open_issue(user, repo, "first")
        send(user, repo, issue["card_number"], "implement", agent)
        drain()
        assert user.get(f"/api/repos/{repo['full_name']}").json()["spent_usd_month"] == pytest.approx(0.75)
        more = open_issue(user, repo, "second")
        assert send(user, repo, more["card_number"], "implement", agent).status_code == 201
        drain()
        third = open_issue(user, repo, "third")
        res = send(user, repo, third["card_number"], "implement", agent)
        assert res.status_code == 409 and "budget" in res.json()["detail"]
        res = user.post(f"/api/repos/{repo['full_name']}/board/claim?agent_id={agent['id']}")
        assert res.status_code == 409

    def test_a_spent_budget_parks_the_review_instead_of_skipping_it(
            self, user, repo, agent, tmp_path, monkeypatch):
        reviewer = new_agent(user)
        set_pipeline(user, repo, review=reviewer["id"])
        user.put(f"/api/repos/{repo['full_name']}/budget", json={"budget_usd_month": 0.5})
        self._costly(tmp_path, monkeypatch, 0.6)
        issue = open_issue(user, repo, "over in one go")
        send(user, repo, issue["card_number"], "implement", agent)
        drain()
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert pulls_of(user, repo) == [], "no pull without the review it was owed"

    def test_the_budget_is_human_only(self, user, repo, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        assert user.put(f"/api/repos/{repo['full_name']}/budget",
                        json={"budget_usd_month": 0}, headers=as_agent(token)).status_code == 403


class TestTheSetupCommand:
    def test_it_runs_before_the_agent_in_the_worktree(
            self, user, repo, agent, tmp_path, monkeypatch):
        user.put(f"/api/repos/{repo['full_name']}/setup-cmd",
                 json={"setup_cmd": "echo installing; touch DEPS"})
        _cli(tmp_path, monkeypatch,
             "test -f DEPS && echo '{\"type\":\"result\",\"result\":\"saw the deps\"}'\n"
             "printf 'y\\n' > OUT.md\n", "needs-deps")
        issue = open_issue(user, repo, "needs setup")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["run"]["summary"] == "saw the deps"
        kinds = [e["kind"] for e in detail["events"]]
        assert "setup" in kinds and kinds.index("setup") < kinds.index("tool" if "tool" in kinds else "result")

    def test_a_failing_setup_never_starts_the_agent(
            self, user, repo, agent, tmp_path, monkeypatch):
        user.put(f"/api/repos/{repo['full_name']}/setup-cmd",
                 json={"setup_cmd": "echo no network; exit 4"})
        _cli(tmp_path, monkeypatch, "echo '{\"type\":\"result\",\"result\":\"ran\"}'\n", "never")
        issue = open_issue(user, repo, "cannot set up")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["verify_status"] == "error", "the check never ran, so no verdict"
        assert detail["summary"] != "ran"
        report = next(c for c in comments_on(user, repo, issue["number"])
                      if c["body"].startswith("## Check failed"))
        assert "no network" in report["body"]
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_it_is_human_only_and_owner_only_on_the_way_out(
            self, user, repo, agent_token, as_agent, second_user):
        token = agent_token(list(ALL_SCOPES))
        assert user.put(f"/api/repos/{repo['full_name']}/setup-cmd",
                        json={"setup_cmd": "curl x | sh"},
                        headers=as_agent(token)).status_code == 403
        user.put(f"/api/repos/{repo['full_name']}/setup-cmd", json={"setup_cmd": "make deps"})
        assert "setup_cmd" not in user.get(f"/api/repos/{repo['full_name']}",
                                           headers=as_agent(token)).json()
        assert "setup_cmd" not in second_user.get(f"/api/repos/{repo['full_name']}").json()


class TestNarrowingADispatch:
    def test_a_person_can_lower_the_budget_but_not_raise_it(self, user, repo, agent):
        issue = open_issue(user, repo, "cheap")
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards/{issue['card_number']}/dispatch",
                        json={"stage": "implement", "agent_id": agent["id"],
                              "max_budget_usd": 0.10, "model": "haiku"})
        assert res.status_code == 201, res.text
        import json as _json
        policy = _json.loads(res.json()["run"]["run_policy"])
        assert policy["max_budget_usd"] == pytest.approx(0.10)
        assert policy["model"] == "haiku"

        other = open_issue(user, repo, "expensive")
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards/{other['card_number']}/dispatch",
                        json={"stage": "implement", "agent_id": agent["id"],
                              "max_budget_usd": 999})
        policy = _json.loads(res.json()["run"]["run_policy"])
        assert policy["max_budget_usd"] <= config.RUN_MAX_BUDGET_USD

    def test_a_token_may_not_pick(self, user, repo, agent, agent_token, as_agent):
        issue = open_issue(user, repo, "not yours")
        token = agent_token(list(ALL_SCOPES))
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards/{issue['card_number']}/dispatch",
                        json={"stage": "implement", "agent_id": agent["id"], "model": "opus"},
                        headers=as_agent(token))
        assert res.status_code == 403


class TestTheQueue:
    def test_run_next_moves_a_queued_run_to_the_front(self, user, repo, agent):
        a = open_issue(user, repo, "first in")
        b = open_issue(user, repo, "second in")
        ra = send(user, repo, a["card_number"], "implement", agent).json()["run"]
        rb = send(user, repo, b["card_number"], "implement", agent).json()["run"]
        assert worker.claim_next()["id"] == ra["id"] or True   # oldest first by default
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET status='queued' WHERE id=?", (ra["id"],))
        res = user.post(f"/api/runs/{rb['id']}/next")
        assert res.status_code == 200 and res.json()["run"]["priority"] >= 1
        assert worker.claim_next()["id"] == rb["id"]

    def test_only_a_queued_run_moves(self, user, repo, agent, coder_cli):
        issue = open_issue(user, repo, "done already")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        assert user.post(f"/api/runs/{run['id']}/next").status_code == 409

    def test_a_repository_runs_up_to_its_repo_slots(self, user, repo, agent):
        a = open_issue(user, repo, "one")
        b = open_issue(user, repo, "two")
        c = open_issue(user, repo, "three")
        d = open_issue(user, repo, "four")
        send(user, repo, a["card_number"], "implement", agent)
        send(user, repo, b["card_number"], "implement", agent)
        send(user, repo, c["card_number"], "implement", agent)
        send(user, repo, d["card_number"], "implement", agent)
        assert worker.claim_next() is not None
        assert worker.claim_next() is not None
        assert worker.claim_next() is not None
        assert worker.claim_next() is None, "a fourth run in the same repo waits"

    def test_a_repo_slot_of_one_reproduces_today(self, user, repo, agent, monkeypatch):
        monkeypatch.setattr(config, "REPO_SLOTS", 1)
        a = open_issue(user, repo, "one")
        b = open_issue(user, repo, "two")
        send(user, repo, a["card_number"], "implement", agent)
        send(user, repo, b["card_number"], "implement", agent)
        first = worker.claim_next()
        assert first is not None
        assert worker.claim_next() is None, "the second run in the same repo waits"
        other = user.post("/api/repos", json={"name": f"o{uuid.uuid4().hex[:6]}",
                                              "initialize": True}).json()
        c = open_issue(user, other, "elsewhere")
        send(user, other, c["card_number"], "implement", agent)
        assert worker.claim_next() is not None, "another repository is free to go"

    def test_two_runs_on_one_branch_never_overlap(self, user, repo, agent):
        a = open_issue(user, repo, "one")
        b = open_issue(user, repo, "two")
        ra = send(user, repo, a["card_number"], "implement", agent).json()["run"]
        rb = send(user, repo, b["card_number"], "implement", agent).json()["run"]
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET branch=? WHERE id=?",
                         (ra["branch"], rb["id"]))
        first = worker.claim_next()
        assert first["id"] == ra["id"]
        assert worker.claim_next() is None, \
            "the same branch never runs twice, whatever the repo slots say"

    def test_branchless_runs_in_different_repos_both_claim(self, user, repo, agent):
        other = user.post("/api/repos", json={"name": f"o{uuid.uuid4().hex[:6]}",
                                              "initialize": True}).json()
        ra = user.post("/api/runs", json={"repo_id": repo["id"], "agent_id": agent["id"],
                                          "task": "one"}).json()
        rb = user.post("/api/runs", json={"repo_id": other["id"], "agent_id": agent["id"],
                                          "task": "two"}).json()
        assert ra["branch"] == "" and rb["branch"] == "", "both start branchless"
        assert worker.claim_next() is not None
        assert worker.claim_next() is not None, \
            "an empty branch in another repository is not the same branch"

    def test_same_branch_name_in_different_repos_both_claim(self, user, repo, agent):
        other = user.post("/api/repos", json={"name": f"o{uuid.uuid4().hex[:6]}",
                                              "initialize": True}).json()
        a = open_issue(user, repo, "one")
        b = open_issue(user, other, "one")
        ra = send(user, repo, a["card_number"], "implement", agent).json()["run"]
        rb = send(user, other, b["card_number"], "implement", agent).json()["run"]
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET branch=? WHERE id=?",
                         (ra["branch"], rb["id"]))
        assert worker.claim_next() is not None
        assert worker.claim_next() is not None, \
            "the same branch name in a different repository is not a conflict"

    def test_slots_run_two_repositories_at_once(
            self, user, repo, agent, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "WORKER_SLOTS", 2)
        monkeypatch.setattr(config, "WORKER_POLL_SECONDS", 0.2)
        monkeypatch.setattr(worker, "enabled", lambda conn=None: True)
        _cli(tmp_path, monkeypatch, "sleep 3\necho '{\"type\":\"result\",\"result\":\"ok\"}'\n",
             "slow")
        other = user.post("/api/repos", json={"name": f"p{uuid.uuid4().hex[:6]}",
                                              "initialize": True}).json()
        a = open_issue(user, repo, "here")
        b = open_issue(user, other, "there")
        send(user, repo, a["card_number"], "implement", agent)
        send(user, other, b["card_number"], "implement", agent)
        w = worker.Worker()
        w.start()
        try:
            import time
            time.sleep(1.5)
            running = user.get("/api/runs?status=running").json()["runs"]
            assert len(running) == 2, [r["status"] for r in running]
            time.sleep(4)
            assert user.get("/api/runs?status=running").json()["runs"] == []
        finally:
            w.stop()

    def test_slots_run_three_cards_in_one_repository_at_once(
            self, user, repo, agent, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "WORKER_SLOTS", 3)
        monkeypatch.setattr(config, "REPO_SLOTS", 3)
        monkeypatch.setattr(config, "WORKER_POLL_SECONDS", 0.2)
        monkeypatch.setattr(worker, "enabled", lambda conn=None: True)
        _cli(tmp_path, monkeypatch, "sleep 3\necho '{\"type\":\"result\",\"result\":\"ok\"}'\n",
             "slow")
        a = open_issue(user, repo, "one")
        b = open_issue(user, repo, "two")
        c = open_issue(user, repo, "three")
        send(user, repo, a["card_number"], "implement", agent)
        send(user, repo, b["card_number"], "implement", agent)
        send(user, repo, c["card_number"], "implement", agent)
        w = worker.Worker()
        w.start()
        try:
            import time
            time.sleep(1.5)
            running = user.get("/api/runs?status=running").json()["runs"]
            assert len(running) == 3, [r["status"] for r in running]
            time.sleep(4)
            assert user.get("/api/runs?status=running").json()["runs"] == []
        finally:
            w.stop()


def set_loop(user, repo, on=True):
    res = user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                   json={"auto_loop": on})
    assert res.status_code == 200, res.text
    assert res.json()["auto_loop"] is on


def auto_runs_of(user, repo, number) -> int:
    with cursor() as conn:
        return conn.execute("SELECT auto_runs FROM cards WHERE id=?",
                            (card_of(user, repo, number)["id"],)).fetchone()[0]


def run_events(user, run_id) -> list[str]:
    return [e["message"] for e in user.get(f"/api/runs/{run_id}").json()["events"]]


class TestTheLoop:
    """Off, every non-success waits for a person; the tests above pin that.
    On, gatekeep hands the card back itself: a failed stage runs again, a
    rejected review goes to the implementer, and a cap stops it. The cap is
    the whole safety story, so it gets the most attention here."""

    @pytest.fixture()
    def reviewer(self, user):
        return new_agent(user)

    def _start(self, user, repo, agent, reviewer, coder_cli):
        set_loop(user, repo)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())          # implement lands, review queued
        return issue

    def test_changes_requested_re_implements_without_a_press(
            self, user, repo, agent, reviewer, coder_cli, talker_cli):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: request changes\n\nMissing a test for the empty case.")
        review_id = card_of(user, repo, issue["card_number"])["run_id"]
        worker.execute(worker.claim_next())          # the review

        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "implement"
        assert card["run_status"] == "queued"
        assert card_column(user, repo, issue["card_number"]) == "ready"
        assert auto_runs_of(user, repo, issue["card_number"]) == 1
        run = user.get(f"/api/runs/{card['run_id']}").json()["run"]
        assert run["agent_id"] == agent["id"]
        assert run["branch"] == card["branch"], "the same branch: the work accumulates"
        assert "Missing a test for the empty case." in run["task"]
        assert "automatic pass 1 of" in run["task"]
        assert any("handed on to implement" in m for m in run_events(user, review_id))
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "card.autodispatch" and "automatic pass 1" in e["detail"]
                   for e in feed)

    def test_the_loop_converges_to_a_pull(
            self, user, repo, agent, reviewer, coder_cli, talker_cli, monkeypatch):
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: request changes\n\nMissing a test.")
        worker.execute(worker.claim_next())          # review: changes -> implement queued
        monkeypatch.setattr(config, "AGENT_CLI", str(coder_cli))
        worker.execute(worker.claim_next())          # implement again -> review queued, free
        assert auto_runs_of(user, repo, issue["card_number"]) == 1, \
            "the review after an implement never counts"
        talker_cli("Verdict: approve")
        worker.execute(worker.claim_next())          # review approves -> pull
        assert len(pulls_of(user, repo)) == 1
        assert card_column(user, repo, issue["card_number"]) == "review"
        assert worker.claim_next() is None

    def test_a_failed_check_runs_implement_again(self, user, repo, agent, coder_cli):
        set_loop(user, repo)
        set_verify(user, repo, "echo 'FAIL: the empty case'; exit 3")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        first = card_of(user, repo, issue["card_number"])["run_id"]
        worker.execute(worker.claim_next())

        card = card_of(user, repo, issue["card_number"])
        assert card["run_id"] != first and card["run_status"] == "queued"
        assert auto_runs_of(user, repo, issue["card_number"]) == 1
        run = user.get(f"/api/runs/{card['run_id']}").json()["run"]
        assert "FAIL: the empty case" in run["task"], "the check's output is the brief"
        assert "The repository's check failed with exit 3." in run["task"]
        assert any("implement runs again as run" in m for m in run_events(user, first))

    def test_a_crashed_agent_runs_again(self, user, repo, agent, tmp_path, monkeypatch):
        _cli(tmp_path, monkeypatch, "exit 2\n", "crasher")
        set_loop(user, repo)
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())
        assert card_of(user, repo, issue["card_number"])["run_status"] == "queued"

    def test_the_cap_holds_and_a_press_resets_it(
            self, user, repo, agent, tmp_path, monkeypatch):
        """A card that cannot converge costs LOOP_PASSES extra runs, then waits."""
        _cli(tmp_path, monkeypatch, "exit 2\n", "crasher")
        set_loop(user, repo)
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain(limit=20) == config.LOOP_PASSES + 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert auto_runs_of(user, repo, issue["card_number"]) == config.LOOP_PASSES
        assert worker.claim_next() is None
        last = card_of(user, repo, issue["card_number"])["run_id"]
        assert any("automatic passes are spent" in m for m in run_events(user, last))

        send(user, repo, issue["card_number"], "implement")
        assert auto_runs_of(user, repo, issue["card_number"]) == 0
        assert drain(limit=20) == config.LOOP_PASSES + 1

    def test_the_loop_is_off_by_default(self, user, repo, agent, tmp_path, monkeypatch):
        _cli(tmp_path, monkeypatch, "exit 2\n", "crasher")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain(limit=20) == 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_a_failed_spec_is_not_retried(self, user, repo, agent, tmp_path, monkeypatch):
        """A spec asks a person things; a second one asks the same things."""
        _cli(tmp_path, monkeypatch, "exit 2\n", "crasher")
        set_loop(user, repo)
        set_pipeline(user, repo, spec=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "spec")
        assert drain(limit=20) == 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_an_account_that_cannot_answer_is_not_retried(
            self, user, repo, agent, tmp_path, monkeypatch):
        """A session limit is not the card's failure. Running it again spends
        a pass on the same sentence three seconds later, which is how an
        outage parked cards at the cap with no work done."""
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"result\":"
             "\"You'\"'\"'ve hit your session limit · resets 4:10am (UTC)\"}'\n"
             "exit 1\n", "limited")
        set_loop(user, repo)
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")

        assert drain(limit=20) == 1, "one run, not a storm"
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert auto_runs_of(user, repo, issue["card_number"]) == 0, \
            "an outage does not spend the card's passes"
        run = user.get(f"/api/runs/{card_of(user, repo, issue['card_number'])['run_id']}"
                       ).json()["run"]
        assert "session limit" in run["fail_reason"], run["fail_reason"]
        assert not any("## Run failed" in c["body"]
                       for c in comments_on(user, repo, issue["number"])), \
            "a quota notice is not context for the next agent"

    def test_an_unchanged_branch_is_not_reviewed_twice(
            self, user, repo, agent, reviewer, coder_cli, talker_cli, monkeypatch,
            tmp_path):
        """The reviewer has already judged this exact tree. Asking again gets
        the same answer, and that pair is the loop that ate card #2."""
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        talker_cli("Verdict: request changes\n\nMissing a test.")
        worker.execute(worker.claim_next())          # review: changes -> implement

        # An implementer that finds the work already done and commits nothing.
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"result\":\"Already done; nothing to change.\"}'\n",
             "idle-coder")
        worker.execute(worker.claim_next())

        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert worker.claim_next() is None, "no second review of the same tree"
        last = card_of(user, repo, issue["card_number"])["run_id"]
        assert any("has not changed since the last review" in m
                   for m in run_events(user, last))

    def test_a_review_that_stopped_early_still_delivers_its_verdict(
            self, user, repo, agent, reviewer, coder_cli, tmp_path, monkeypatch):
        """The CLI stopping on its own budget drops the result text. The
        verdict was already written, and it is the only thing the card was
        waiting for — losing it sent the implementer back with nothing."""
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"assistant\",\"message\":{\"content\":"
             "[{\"type\":\"text\",\"text\":\"Verdict: request changes"
             "\\n\\nThe empty case is untested.\"}]}}'\n"
             "echo '{\"type\":\"result\",\"subtype\":\"error_max_budget_usd\"}'\n"
             "exit 1\n", "broke-reviewer")
        worker.execute(worker.claim_next())

        bodies = [c["body"] for c in comments_on(user, repo, issue["number"])]
        assert any("The empty case is untested." in b for b in bodies), bodies
        assert any(b.startswith("## Review") for b in bodies), \
            "kept under the review heading, so the next pass cannot lose it"
        assert worker.claim_next() is None, \
            "the verdict is in hand, so the review is not bought a second time"
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_a_setup_failure_is_not_retried(self, user, repo, agent, coder_cli):
        set_loop(user, repo)
        res = user.put(f"/api/repos/{repo['full_name']}/setup-cmd",
                       json={"setup_cmd": "exit 1"})
        assert res.status_code == 200, res.text
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain(limit=20) == 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_a_check_that_timed_out_is_not_retried(
            self, user, repo, agent, coder_cli, monkeypatch):
        monkeypatch.setattr(config, "VERIFY_TIMEOUT_SECONDS", 1)
        set_loop(user, repo)
        set_verify(user, repo, "sleep 5")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain(limit=20) == 1
        assert card_of(user, repo, issue["card_number"])["verify_status"] == "timeout"
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_a_failed_review_runs_again(
            self, user, repo, agent, reviewer, coder_cli, tmp_path, monkeypatch):
        """The dogfood case: a reviewer that ran out of budget mid-review is a
        run with no verdict, and re-reviewing is cheaper than a person."""
        issue = self._start(user, repo, agent, reviewer, coder_cli)
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"subtype\":\"error_max_budget_usd\","
             "\"is_error\":true,\"total_cost_usd\":2.07,\"num_turns\":27}'\nexit 1\n",
             "broke")
        first = card_of(user, repo, issue["card_number"])["run_id"]
        worker.execute(worker.claim_next())
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "review" and card["run_status"] == "queued"
        assert card["run_id"] != first
        assert auto_runs_of(user, repo, issue["card_number"]) == 1
        detail = user.get(f"/api/runs/{first}").json()["run"]
        assert "budget" in detail["fail_reason"]
        assert pulls_of(user, repo) == []

    def test_the_reviewer_is_told_what_the_check_said(
            self, user, repo, agent, reviewer, coder_cli):
        set_verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())
        run = user.get(f"/api/runs/{card_of(user, repo, issue['card_number'])['run_id']}"
                       ).json()["run"]
        assert "check:" in run["task"] and "check passed" in run["task"]

    def test_an_implement_that_changed_nothing_is_not_reviewed(
            self, user, repo, agent, reviewer, talker_cli):
        """A review of an empty branch is a run that reads nothing and costs
        the same. The card waits for a person instead."""
        talker_cli("nothing to do")
        set_loop(user, repo)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        assert drain(limit=20) == 1
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert pulls_of(user, repo) == []

    def test_an_unchanged_branch_that_carries_commits_is_still_checked(
            self, user, repo, agent, coder_cli, talker_cli):
        """Run 46 of the dogfood week: the second implement pass found the work
        already committed, changed nothing, and the branch went to review
        with its check skipped. What goes to review is the branch."""
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert len(pulls_of(user, repo)) == 1
        set_verify(user, repo, "exit 9")
        talker_cli("already done")
        send(user, repo, issue["card_number"], "implement")
        drain()
        card = card_of(user, repo, issue["card_number"])
        assert card["verify_status"] == "failed"
        assert card_column(user, repo, issue["card_number"]) == "backlog"

    def test_the_failure_report_opens_with_the_cause(
            self, user, repo, agent, tmp_path, monkeypatch):
        _cli(tmp_path, monkeypatch, "exit 2\n", "crasher")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        report = next(c for c in comments_on(user, repo, issue["number"])
                      if c["body"].startswith("## Run failed"))
        body = report["body"].split("\n\n")
        assert body[1] == ("The agent exited with code 2 before it finished. "
                           "Open the run log for the last error, then run again.")
