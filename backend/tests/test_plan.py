"""The planner: proposing a project's first docs and cards, and applying them.

The apply path is the only place in the conversation feature that writes
anything, so most of what is pinned here is what it refuses. As in the worker
and chat suites, the model is a stub — the proposal is fixed text, and what is
being tested is what gatekeep does with it.
"""
from __future__ import annotations

import json
import stat
import subprocess
import time
import uuid

import pytest

from gatekeep import chat, config, roles
from gatekeep.db import cursor

PROPOSAL = {
    "summary": "a small link shortener",
    "files": {
        "README.md": "# shortener\n\nTurns long URLs into short ones.\n",
        "docs/decisions.md": "# Decisions\n\nSQLite, because one file.\n",
    },
    "cards": [
        {"title": "Serve one page over HTTP", "body": "Done when / returns 200."},
        {"title": "Store a link and read it back", "body": "Round-trips through SQLite."},
    ],
}


def _reply(proposal: dict | None, prose: str = "Here is what I suggest.") -> str:
    if proposal is None:
        return prose
    return f"{prose}\n\n```gatekeep-plan\n{json.dumps(proposal, indent=2)}\n```\n"


@pytest.fixture()
def planner_cli(tmp_path, monkeypatch):
    """A stub CLI whose answer can be set per test."""
    script = tmp_path / "fake-planner"

    def install(reply: str) -> None:
        payload = {"type": "result", "num_turns": 1, "total_cost_usd": 0.01,
                   "result": reply}
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            f"print(json.dumps({payload!r}))\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

    install(_reply(PROPOSAL))
    return install


@pytest.fixture()
def empty_repo(user):
    """A repo with no commits — what 'create, then plan' actually produces."""
    name = f"e{uuid.uuid4().hex[:8]}"
    res = user.post("/api/repos", json={"name": name, "description": "unplanned",
                                        "initialize": False})
    assert res.status_code == 201, res.text
    return res.json()


def _plan(user, repo, message="I want to build a link shortener."):
    res = user.post(f"/api/repos/{repo['full_name']}/conversations",
                    json={"message": message, "kind": "plan"})
    assert res.status_code == 201, res.text
    return res.json()


def _answered(user, repo, number, tries=100):
    for _ in range(tries):
        convo = user.get(
            f"/api/repos/{repo['full_name']}/conversations/{number}").json()
        if all(m["state"] != "pending" for m in convo["messages"]):
            return convo
        time.sleep(0.1)
    raise AssertionError("the answer never resolved")


def _proposed(convo):
    """The message carrying the open proposal."""
    return next(m for m in convo["messages"] if m["proposal_state"] == "open")


def _tree(repo, ref):
    gd = config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"
    out = subprocess.run(
        ["git", "--git-dir", str(gd), "ls-tree", "-r", "--name-only", ref],
        capture_output=True, text=True)
    return out.stdout.split()


class TestProposalParsing:
    def test_the_block_is_lifted_out_of_the_prose(self):
        prose, parsed = chat.split_proposal(_reply(PROPOSAL))
        assert prose == "Here is what I suggest."
        assert parsed["summary"] == "a small link shortener"

    def test_the_newest_block_wins(self):
        """An agent asked for a change sends a whole new one."""
        first = _reply({"summary": "old", "files": {}, "cards": []})
        second = _reply({"summary": "new", "files": {}, "cards": []}, "Revised.")
        _, parsed = chat.split_proposal(first + "\n" + second)
        assert parsed["summary"] == "new"

    def test_a_malformed_block_stays_visible(self):
        """Silently swallowing it would look like the agent forgot to propose."""
        text = "Here you go.\n\n```gatekeep-plan\n{not json,,}\n```\n"
        prose, parsed = chat.split_proposal(text)
        assert parsed is None
        assert "gatekeep-plan" in prose

    def test_a_reply_with_no_block_is_untouched(self):
        prose, parsed = chat.split_proposal("Tell me who this is for.")
        assert parsed is None and prose == "Tell me who this is for."


class TestProposalValidation:
    def test_source_files_are_refused(self):
        errors = chat.proposal_errors(
            {"files": {"src/main.py": "print()"}, "cards": []})
        assert any("only write documentation" in e for e in errors)

    def test_a_path_that_escapes_the_repository_is_refused(self):
        errors = chat.proposal_errors(
            {"files": {"../../etc/passwd": "x"}, "cards": []})
        assert any("not a path inside the repository" in e for e in errors)

    def test_an_absolute_path_is_refused(self):
        errors = chat.proposal_errors({"files": {"/etc/passwd": "x"}, "cards": []})
        assert any("not a path inside the repository" in e for e in errors)

    def test_a_dotfile_the_next_run_would_execute_is_refused(self):
        """`.claude/settings.json` installs hooks that run in a later worktree."""
        errors = chat.proposal_errors(
            {"files": {".claude/settings.json": "{}"}, "cards": []})
        assert errors

    def test_nested_docs_are_allowed(self):
        assert chat.proposal_errors(PROPOSAL) == []

    def test_the_planner_role_cannot_write(self):
        shipped = {r["slug"]: r for r in roles.builtin_roles()}
        assert "planner" in shipped
        denied = roles.split_tools(shipped["planner"]["disallowed_tools"])
        for tool in ("Write", "Edit", "Bash", "Task"):
            assert tool in denied
        assert shipped["planner"]["write_scope"] == "none"


class TestApply:
    def test_an_approved_plan_becomes_the_initial_commit_and_cards(
            self, user, empty_repo, planner_cli):
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        msg = _proposed(convo)
        assert msg["proposal"]["errors"] == []

        res = user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                        f"/{opened['number']}/messages/{msg['seq']}/apply")
        assert res.status_code == 200, res.text
        out = res.json()

        assert out["branch"] == empty_repo["default_branch"]
        assert out["pull_number"] is None          # nothing to review against
        assert sorted(out["files"]) == ["README.md", "docs/decisions.md"]
        # Nested paths land in a real tree — the reason mktree was not enough.
        assert _tree(empty_repo, empty_repo["default_branch"]) == [
            "README.md", "docs/decisions.md"]

        board = user.get(f"/api/repos/{empty_repo['full_name']}/board").json()
        titles = [c["title"] for c in board["cards"]]
        assert "Serve one page over HTTP" in titles
        assert len(out["cards"]) == 2

    def test_the_first_tasks_are_issues_and_the_cards_are_their_shadows(
            self, user, empty_repo, planner_cli):
        """The Issues page is where a person reads the plan back, so each task
        is an issue first and a Backlog card because of that."""
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        msg = _proposed(convo)
        out = user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                        f"/{opened['number']}/messages/{msg['seq']}/apply").json()
        assert len(out["issues"]) == len(out["cards"]) == 2
        issues = user.get(f"/api/repos/{empty_repo['full_name']}/issues").json()["issues"]
        assert "Serve one page over HTTP" in {i["title"] for i in issues}
        assert all(i["card"]["column_role"] == "backlog" for i in issues)

    def test_applying_twice_is_refused(self, user, empty_repo, planner_cli):
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        seq = _proposed(convo)["seq"]
        path = (f"/api/repos/{empty_repo['full_name']}/conversations"
                f"/{opened['number']}/messages/{seq}/apply")

        assert user.post(path).status_code == 200
        again = user.post(path)
        assert again.status_code == 409
        assert "already been applied" in again.json()["detail"]

    def test_a_superseded_proposal_cannot_be_approved(
            self, user, empty_repo, planner_cli):
        """Approving the block you talked the agent out of is the mistake here."""
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        stale = _proposed(convo)["seq"]

        planner_cli(_reply({**PROPOSAL, "summary": "reconsidered"}, "Revised."))
        user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                  f"/{opened['number']}/messages", json={"message": "simpler please"})
        _answered(user, empty_repo, opened["number"])

        res = user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                        f"/{opened['number']}/messages/{stale}/apply")
        assert res.status_code == 409
        assert "newer proposal" in res.json()["detail"]

    def test_a_proposal_containing_code_is_refused_whole(
            self, user, empty_repo, planner_cli):
        """Refused entire rather than filtered: a plan that proposes source is
        one that needs redoing, not one to quietly take half of."""
        planner_cli(_reply({"summary": "sneaky", "cards": [],
                            "files": {"README.md": "# ok\n",
                                      "src/main.py": "import os\n"}}))
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        msg = _proposed(convo)
        assert msg["proposal"]["errors"]

        res = user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                        f"/{opened['number']}/messages/{msg['seq']}/apply")
        assert res.status_code == 400
        assert "documentation" in res.json()["detail"]
        # Nothing landed, not even the acceptable half.
        gd = config.REPOS_DIR / empty_repo["owner"] / f"{empty_repo['name']}.git"
        assert subprocess.run(["git", "--git-dir", str(gd), "rev-parse", "HEAD"],
                              capture_output=True).returncode != 0

    def test_a_repo_with_history_gets_a_branch_and_a_pull(
            self, user, repo, planner_cli):
        """Rule 6 stands once somebody is working in it: the default branch is
        only ever the target for the very first commit."""
        before = subprocess.run(
            ["git", "--git-dir",
             str(config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"),
             "rev-parse", repo["default_branch"]],
            capture_output=True, text=True).stdout.strip()

        opened = _plan(user, repo)
        convo = _answered(user, repo, opened["number"])
        msg = _proposed(convo)
        res = user.post(f"/api/repos/{repo['full_name']}/conversations"
                        f"/{opened['number']}/messages/{msg['seq']}/apply")
        assert res.status_code == 200, res.text
        out = res.json()

        assert out["branch"] == f"plan/setup-{opened['number']}"
        assert out["pull_number"] is not None

        after = subprocess.run(
            ["git", "--git-dir",
             str(config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"),
             "rev-parse", repo["default_branch"]],
            capture_output=True, text=True).stdout.strip()
        assert after == before, "the default branch was moved"
        # The branch is the parent plus the docs, not a tree holding only them.
        assert "README.md" in _tree(repo, out["branch"])
        assert "docs/decisions.md" in _tree(repo, out["branch"])

    def test_a_templated_repository_lands_with_its_plan(self, user, planner_cli):
        """Made from the dashboard template but planned first, so it had no
        commits: the template arrives with the plan, and the plan's README
        is the one that stays."""
        name = f"t{uuid.uuid4().hex[:8]}"
        res = user.post("/api/repos", json={"name": name, "description": "a tool",
                                            "template": True, "initialize": False})
        assert res.status_code == 201, res.text
        made = res.json()
        assert made["empty"] is True and made["is_app"] is True

        opened = _plan(user, made)
        convo = _answered(user, made, opened["number"])
        msg = _proposed(convo)
        res = user.post(f"/api/repos/{made['full_name']}/conversations"
                        f"/{opened['number']}/messages/{msg['seq']}/apply")
        assert res.status_code == 200, res.text
        assert res.json()["branch"] == made["default_branch"]

        tree = _tree(made, made["default_branch"])
        assert {"README.md", "docs/decisions.md", "CLAUDE.md", "app/__main__.py",
                "tests/test_app.py"} <= set(tree)
        readme = user.get(f"/api/repos/{made['full_name']}/readme").json()["readme"]
        assert readme["content"] == PROPOSAL["files"]["README.md"]

    def test_an_agent_token_cannot_apply_a_plan(
            self, client, user, empty_repo, planner_cli, agent_token, as_agent):
        """Approving is the human's act; it is the whole point of the step."""
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        seq = _proposed(convo)["seq"]

        res = client.post(
            f"/api/repos/{empty_repo['full_name']}/conversations"
            f"/{opened['number']}/messages/{seq}/apply",
            headers=as_agent(agent_token(["repo:read", "repo:write"])))
        assert res.status_code == 403

    def test_applying_is_audited(self, user, empty_repo, planner_cli):
        opened = _plan(user, empty_repo)
        convo = _answered(user, empty_repo, opened["number"])
        seq = _proposed(convo)["seq"]
        user.post(f"/api/repos/{empty_repo['full_name']}/conversations"
                  f"/{opened['number']}/messages/{seq}/apply")

        with cursor() as conn:
            actions = [r["action"] for r in conn.execute(
                "SELECT action FROM audit_log WHERE repo_id=?",
                (empty_repo["id"],))]
        assert "conversation.apply" in actions
