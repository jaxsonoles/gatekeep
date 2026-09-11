"""The board as a pipeline: a card walking columns, and the brakes on it.

The interesting tests here are the ones that stop things — the auto-run cap and
the two that keep an agent from switching automation on for itself. A chain
that advances is easy; a chain that knows when to stop is the feature.
"""
from __future__ import annotations

import stat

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


@pytest.fixture()
def stub_cli(tmp_path, monkeypatch):
    script = tmp_path / "pipeline-agent"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "mkdir -p docs\n"
        "printf 'done\\n' > docs/out.md\n"
        "echo '{\"type\":\"result\",\"result\":\"ok\",\"num_turns\":1}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


def cols(user, repo):
    return user.get(f"/api/repos/{repo['full_name']}/board").json()["columns"]


def col_named(user, repo, name):
    return next(c for c in cols(user, repo) if c["name"] == name)


def card_column(user, repo, number):
    board = user.get(f"/api/repos/{repo['full_name']}/board").json()
    card = next(c for c in board["cards"] if c["number"] == number)
    return next(c["name"] for c in board["columns"] if c["id"] == card["column_id"])


def automate(user, repo, column, agent, on=True, then=None):
    body = {"agent_id": agent["id"], "auto_dispatch": on}
    if then is not None:
        body["on_success_column_id"] = then
    res = user.put(
        f"/api/repos/{repo['full_name']}/board/columns/{column['id']}/automation",
        json=body)
    assert res.status_code == 200, res.text
    return res.json()


def drain(limit=10):
    """Run whatever automation has queued, one at a time, like the worker."""
    done = 0
    while done < limit:
        run = worker.claim_next()
        if run is None:
            return done
        worker.execute(run)
        done += 1
    return done


class TestAutomationIsHumanOnly:
    def test_an_agent_cannot_switch_automation_on(
            self, user, repo, agent, agent_token, as_agent):
        """The sharp edge: a column pointed at an implementing agent with the
        switch on is an unattended implementation loop the agent granted
        itself."""
        token = agent_token(list(ALL_SCOPES))
        column = col_named(user, repo, "Ready")
        res = user.put(
            f"/api/repos/{repo['full_name']}/board/columns/{column['id']}/automation",
            json={"agent_id": agent["id"], "auto_dispatch": True},
            headers=as_agent(token))
        assert res.status_code == 403

    def test_the_general_column_patch_cannot_reach_automation(
            self, user, repo, agent, agent_token, as_agent):
        """PATCH /columns only needs 'board:write', which agents legitimately
        hold — the same trap as putting verify_cmd in the repo PATCH."""
        token = agent_token(["board:write"])
        column = col_named(user, repo, "Ready")
        res = user.patch(
            f"/api/repos/{repo['full_name']}/board/columns/{column['id']}",
            json={"auto_dispatch": True, "agent_id": agent["id"]},
            headers=as_agent(token))
        assert res.status_code == 200, "the patch itself is fine; it ignores the field"
        after = col_named(user, repo, "Ready")
        assert after["auto_dispatch"] == 0
        assert after["agent_id"] is None

    def test_turning_it_on_names_the_person_in_the_audit(self, user, repo, agent):
        column = col_named(user, repo, "Ready")
        automate(user, repo, column, agent)
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()
        entry = next(e for e in feed["events"] if e["action"] == "column.automation")
        assert entry["actor_kind"] == "user"


class TestValidation:
    def test_a_column_cannot_hand_a_card_to_itself(self, user, repo, agent):
        column = col_named(user, repo, "Ready")
        res = user.put(
            f"/api/repos/{repo['full_name']}/board/columns/{column['id']}/automation",
            json={"agent_id": agent["id"], "auto_dispatch": True,
                  "on_success_column_id": column["id"]})
        assert res.status_code == 400

    def test_automation_without_an_agent_is_refused(self, user, repo):
        column = col_named(user, repo, "Ready")
        res = user.put(
            f"/api/repos/{repo['full_name']}/board/columns/{column['id']}/automation",
            json={"auto_dispatch": True})
        assert res.status_code == 400


class TestNothingChangesUntilYouTurnItOn:
    def test_a_default_board_behaves_exactly_as_before(
            self, user, repo, agent, stub_cli):
        """Independent landability: an untouched board must not notice this
        feature exists."""
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "ordinary"}).json()
        user.post(f"{base}/cards/{card['number']}/dispatch",
                  json={"agent_id": agent["id"]})
        ran = drain()
        board = user.get(base).json()
        runs = user.get("/api/runs").json()["runs"]
        assert card_column(user, repo, card["number"]) == "Review", (
            f"ran={ran} col={card_column(user, repo, card['number'])} "
            f"runs={[(r['id'], r['status'], r['summary'][:60]) for r in runs[:4]]}")
        assert user.get(f"{base}").json()["cards"][0]["auto_runs"] == 0


class TestTheChain:
    def _pipeline(self, user, repo, agent):
        """Ready --auto--> In progress --auto--> Review (the human's column)."""
        automate(user, repo, col_named(user, repo, "Ready"), agent)
        automate(user, repo, col_named(user, repo, "In progress"), agent)
        return f"/api/repos/{repo['full_name']}/board"

    def test_a_card_dropped_into_an_automated_column_starts_a_run(
            self, user, repo, agent, stub_cli):
        base = self._pipeline(user, repo, agent)
        card = user.post(f"{base}/cards", json={"title": "walk"}).json()
        ready = col_named(user, repo, "Ready")
        out = user.post(f"{base}/cards/{card['number']}/move",
                        json={"column_id": ready["id"], "index": 0}).json()
        assert "run" in out, "arriving in an automated column must open a run"

    def test_the_card_walks_to_the_first_column_without_automation(
            self, user, repo, agent, stub_cli):
        """Where the walk stops is the whole design: a column with the switch
        off is the human's, and that is how a gate is expressed."""
        base = self._pipeline(user, repo, agent)
        card = user.post(f"{base}/cards", json={"title": "walk"}).json()
        ready = col_named(user, repo, "Ready")
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": ready["id"], "index": 0})
        drain()
        assert card_column(user, repo, card["number"]) == "Review"

    def test_a_failed_run_stops_the_chain(self, user, repo, agent,
                                          tmp_path, monkeypatch):
        script = tmp_path / "failing-agent"
        script.write_text("#!/usr/bin/env bash\necho 'nope' >&2\nexit 3\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        base = self._pipeline(user, repo, agent)
        card = user.post(f"{base}/cards", json={"title": "doomed"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Ready")["id"], "index": 0})
        drain()
        assert card_column(user, repo, card["number"]) != "Review"

    def test_a_verify_failure_does_not_advance_the_card(
            self, user, repo, agent, stub_cli):
        """The reason the verify gate landed first: a chain must not carry a
        broken tree into the next stage."""
        user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                 json={"verify_cmd": "exit 1"})
        base = self._pipeline(user, repo, agent)
        card = user.post(f"{base}/cards", json={"title": "broken"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Ready")["id"], "index": 0})
        drain()
        assert card_column(user, repo, card["number"]) == "Ready"


class TestTheBrakes:
    def test_a_self_referential_column_stops_at_the_cap(
            self, user, repo, agent, stub_cli, monkeypatch):
        """A column that hands cards to the column it sits in is a loop. The
        cap is what makes that an annoyance instead of an unbounded bill."""
        monkeypatch.setattr(config, "MAX_AUTO_RUNS_PER_CARD", 3)
        base = f"/api/repos/{repo['full_name']}/board"
        ready, doing = col_named(user, repo, "Ready"), col_named(user, repo, "In progress")
        automate(user, repo, ready, agent, then=doing["id"])
        automate(user, repo, doing, agent, then=ready["id"])

        card = user.post(f"{base}/cards", json={"title": "loop"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": ready["id"], "index": 0})
        ran = drain(limit=25)
        assert ran == 3, f"the cap did not hold — {ran} runs"

        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "card.autostop" for e in feed)

    def test_a_human_move_lets_the_chain_start_again(
            self, user, repo, agent, stub_cli, monkeypatch):
        monkeypatch.setattr(config, "MAX_AUTO_RUNS_PER_CARD", 2)
        base = f"/api/repos/{repo['full_name']}/board"
        ready, doing = col_named(user, repo, "Ready"), col_named(user, repo, "In progress")
        automate(user, repo, ready, agent, then=doing["id"])
        automate(user, repo, doing, agent, then=ready["id"])

        card = user.post(f"{base}/cards", json={"title": "loop"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": ready["id"], "index": 0})
        assert drain(limit=25) == 2

        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Backlog")["id"], "index": 0})
        board = user.get(base).json()
        moved = next(c for c in board["cards"] if c["number"] == card["number"])
        assert moved["auto_runs"] == 0

    def test_a_card_already_running_is_not_handed_to_a_second_agent(
            self, user, repo, agent, stub_cli):
        base = f"/api/repos/{repo['full_name']}/board"
        ready = col_named(user, repo, "Ready")
        automate(user, repo, ready, agent)
        card = user.post(f"{base}/cards", json={"title": "busy"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": ready["id"], "index": 0})
        out = user.post(f"{base}/cards/{card['number']}/move",
                        json={"column_id": ready["id"], "index": 0}).json()
        assert "run" not in out

    def test_automation_off_on_a_column_never_dispatches(
            self, user, repo, agent, stub_cli):
        base = f"/api/repos/{repo['full_name']}/board"
        ready = col_named(user, repo, "Ready")
        automate(user, repo, ready, agent, on=False)
        card = user.post(f"{base}/cards", json={"title": "manual"}).json()
        out = user.post(f"{base}/cards/{card['number']}/move",
                        json={"column_id": ready["id"], "index": 0}).json()
        assert "run" not in out


class TestAttribution:
    def test_an_automated_run_is_opened_by_gatekeep_not_by_a_person(
            self, user, repo, agent, stub_cli):
        """Nobody clicked anything. Recording a user here would put their name
        on a decision they did not make; recording the agent would park the run
        at the approval gate and stall every chain."""
        base = f"/api/repos/{repo['full_name']}/board"
        ready = col_named(user, repo, "Ready")
        automate(user, repo, ready, agent)
        card = user.post(f"{base}/cards", json={"title": "who"}).json()
        run = user.post(f"{base}/cards/{card['number']}/move",
                        json={"column_id": ready["id"], "index": 0}).json()["run"]
        assert run["status"] == "queued", "an automated run must not stall at the gate"

        events = user.get(f"/api/runs/{run['id']}").json()["events"]
        assert any("system 'pipeline'" in e["message"] for e in events)
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "card.autodispatch" for e in feed)


class TestTheBranchAccumulates:
    """Each stage must build on the last one's work.

    `worktree add -B <branch> ... <base>` resets the branch to `base`, so
    pointing it at the default branch made every stage silently wipe the one
    before it — the spec the plan agent is meant to read, and the plan the
    implement agent is meant to follow. The chain looked like it worked and
    produced a branch with only the last stage's file on it.
    """

    def _stage_stub(self, tmp_path, monkeypatch, filename):
        script = tmp_path / f"stage-{filename.replace('/', '-')}"
        script.write_text(
            "#!/usr/bin/env bash\n"
            "mkdir -p $(dirname " + filename + ")\n"
            f"printf 'from {filename}\\n' > {filename}\n"
            "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

    def _tree(self, repo, branch):
        import subprocess
        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        return subprocess.run(
            ["git", "--git-dir", str(git_dir), "ls-tree", "-r", "--name-only", branch],
            capture_output=True, text=True, check=True).stdout

    def test_a_second_run_keeps_what_the_first_committed(
            self, user, repo, agent, tmp_path, monkeypatch):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "two stages"}).json()

        self._stage_stub(tmp_path, monkeypatch, "docs/specs/one.md")
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())

        self._stage_stub(tmp_path, monkeypatch, "docs/plans/two.md")
        user.post(f"{base}/cards/{card['number']}/dispatch",
                  json={"agent_id": agent["id"]})
        worker.execute(worker.claim_next())

        listed = self._tree(repo, run["branch"])
        assert "docs/plans/two.md" in listed
        assert "docs/specs/one.md" in listed, "the second stage wiped the first"

    def test_the_next_stage_can_read_the_previous_stages_file(
            self, user, repo, agent, tmp_path, monkeypatch):
        """The point of committing artifacts at all: the next agent finds them
        in its worktree instead of re-deriving them."""
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "handoff"}).json()

        self._stage_stub(tmp_path, monkeypatch, "docs/specs/one.md")
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())

        # A stub that only succeeds if the earlier file is on disk beside it.
        script = tmp_path / "reader"
        script.write_text(
            "#!/usr/bin/env bash\n"
            "test -f docs/specs/one.md || exit 9\n"
            "printf 'read it\\n' > docs/plans/two.md\n"
            "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        second = user.post(f"{base}/cards/{card['number']}/dispatch",
                           json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{second['id']}").json()["run"]
        assert detail["status"] == "succeeded", "the earlier stage's file was missing"
        assert run["branch"] == second["branch"]


class TestCommitSubject:
    def test_the_commit_is_named_after_the_card(
            self, user, repo, agent, stub_cli):
        """The prompt opens with a '# Ticket' heading, so its first line stopped
        being a usable commit subject when that envelope arrived."""
        import subprocess
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={
            "title": "Add a retry helper", "body": "some context"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())

        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        subject = subprocess.run(
            ["git", "--git-dir", str(git_dir), "log", "-1", "--format=%s",
             run["branch"]], capture_output=True, text=True, check=True).stdout.strip()
        assert subject == "Add a retry helper"


def open_pull_on(user, repo, column, agent=None, auto=False):
    body = {"agent_id": agent["id"] if agent else None,
            "auto_dispatch": auto, "open_pull": True}
    res = user.put(
        f"/api/repos/{repo['full_name']}/board/columns/{column['id']}/automation",
        json=body)
    assert res.status_code == 200, res.text


class TestAgentsOpenTheirOwnPulls:
    """`cards.pull_number` was in the schema from the first release and never
    written. This is what writes it."""

    def _chain(self, user, repo, agent):
        """Ready --auto--> In progress, which opens a pull and stops."""
        automate(user, repo, col_named(user, repo, "Ready"), agent,
                 then=col_named(user, repo, "In progress")["id"])
        open_pull_on(user, repo, col_named(user, repo, "In progress"))
        return f"/api/repos/{repo['full_name']}/board"

    def _start(self, user, repo, agent, title="Add an export button"):
        base = self._chain(user, repo, agent)
        card = user.post(f"{base}/cards", json={"title": title}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Ready")["id"], "index": 0})
        drain()
        return base, card

    def test_a_finished_card_arrives_with_a_pull(self, user, repo, agent, stub_cli):
        base, card = self._start(user, repo, agent)
        pulls = user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"]
        assert len(pulls) == 1
        pull = pulls[0]
        assert pull["title"] == "Add an export button"
        assert pull["head_branch"].startswith("agent/card-")
        assert pull["base_branch"] == repo["default_branch"]

    def test_the_card_points_at_its_pull(self, user, repo, agent, stub_cli):
        base, card = self._start(user, repo, agent)
        board = user.get(base).json()
        tile = next(c for c in board["cards"] if c["number"] == card["number"])
        assert tile["pull_number"] is not None
        assert tile["pull_state"] == "open"

    def test_the_pull_is_attributed_to_the_agent(self, user, repo, agent, stub_cli):
        self._start(user, repo, agent)
        pull = user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"][0]
        assert pull["author"]["kind"] == "agent"
        assert pull["author"]["name"] == agent["name"]

    def test_the_body_carries_the_agents_own_summary(self, user, repo, agent, stub_cli):
        """What a human reads first should be what the agent actually said, not
        a template restating the card back at them."""
        self._start(user, repo, agent)
        detail = user.get(f"/api/repos/{repo['full_name']}/pulls/1").json()["pull"]
        assert "ok" in detail["body"]
        assert "run #" in detail["body"]

    def test_no_pull_when_the_branch_has_no_commits(
            self, user, repo, agent, tmp_path, monkeypatch):
        """An agent that changed nothing has nothing to review."""
        script = tmp_path / "idle-agent"
        script.write_text("#!/usr/bin/env bash\n"
                          "echo '{\"type\":\"result\",\"result\":\"nothing to do\"}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))
        self._start(user, repo, agent)
        assert user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"] == []

    def test_a_second_run_updates_the_pull_instead_of_opening_another(
            self, user, repo, agent, stub_cli):
        """One card, one branch, one pull — however many agents touched it."""
        base, card = self._start(user, repo, agent)
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Ready")["id"], "index": 0})
        drain()
        pulls = user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"]
        assert len(pulls) == 1, "a re-run opened a second pull"

    def test_the_default_branch_is_still_untouched(self, user, repo, agent, stub_cli):
        """Rule 6, extended to the pull path: opening one must not merge it."""
        import subprocess
        git_dir = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
        head = lambda: subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", repo["default_branch"]],
            capture_output=True, text=True, check=True).stdout.strip()
        before = head()
        self._start(user, repo, agent)
        assert head() == before

    def test_a_column_without_the_flag_opens_nothing(
            self, user, repo, agent, stub_cli):
        base = f"/api/repos/{repo['full_name']}/board"
        automate(user, repo, col_named(user, repo, "Ready"), agent)
        card = user.post(f"{base}/cards", json={"title": "quiet"}).json()
        user.post(f"{base}/cards/{card['number']}/move",
                  json={"column_id": col_named(user, repo, "Ready")["id"], "index": 0})
        drain()
        assert user.get(f"/api/repos/{repo['full_name']}/pulls").json()["pulls"] == []
