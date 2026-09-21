"""The run executor.

The expensive part of a run is the coding-agent CLI, so these tests swap it for
a stub that speaks the same stream-json protocol. That keeps the whole pipeline
under test — worktree, streaming, commit, card movement, cleanup — without
spending a single token.
"""
import json
import os
import stat
import subprocess
import threading
import time

import pytest

from gatekeep import config, roles, worker
from gatekeep.db import cursor


@pytest.fixture(autouse=True)
def quiet_queue(client):
    """Start every worker test from an empty queue.

    Other suites dispatch cards and leave the resulting runs queued, and
    `claim_next` deliberately takes the oldest run in the database — so without
    this the worker tests would pick up someone else's work.

    Depends on `client` so the app's lifespan has created the schema: without it
    this file only passes when some earlier file happened to run first.
    """
    with cursor() as conn:
        conn.execute(
            "UPDATE agent_runs SET status='cancelled' "
            "WHERE status IN ('queued','running')")
    yield


class TestStreamParsing:
    def test_init_event_reports_tool_count(self):
        line = json.dumps({"type": "system", "subtype": "init",
                           "tools": ["Read", "Write", "Bash"]})
        assert worker.summarize_line(line) == ("system", "session started — 3 tools available")

    def test_assistant_text_becomes_a_message(self):
        line = json.dumps({"type": "assistant", "message": {
            "content": [{"type": "text", "text": "  Looking at the repo.  "}]}})
        assert worker.summarize_line(line) == ("message", "Looking at the repo.")

    def test_tool_use_records_name_and_target(self):
        line = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Write",
             "input": {"file_path": "/tmp/x/CONTRIBUTING.md"}}]}})
        kind, msg = worker.summarize_line(line)
        assert kind == "tool"
        assert msg == "Write(/tmp/x/CONTRIBUTING.md)"

    def test_tool_use_without_a_recognised_target_still_reports(self):
        line = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Mystery", "input": {"whatever": 1}}]}})
        assert worker.summarize_line(line) == ("tool", "Mystery()")

    def test_result_event_carries_turns_and_cost(self):
        line = json.dumps({"type": "result", "num_turns": 7,
                           "total_cost_usd": 0.3554})
        kind, msg = worker.summarize_line(line)
        assert kind == "result"
        assert "7 turns" in msg and "$0.3554" in msg

    @pytest.mark.parametrize("junk", ["", "not json", "[]", "null", '{"type":"other"}'])
    def test_unparseable_lines_are_dropped(self, junk):
        assert worker.summarize_line(junk) is None

    def test_final_text_is_taken_from_the_result_event(self):
        line = json.dumps({"type": "result", "result": "Added CONTRIBUTING.md"})
        assert worker.final_text(line) == "Added CONTRIBUTING.md"

    def test_final_text_ignores_other_events(self):
        assert worker.final_text(json.dumps({"type": "assistant"})) is None


class TestEnvironment:
    def test_api_keys_are_stripped(self, monkeypatch):
        """Subscription auth only — a stray key must not reach the CLI."""
        for name in worker.BANNED_ENV:
            monkeypatch.setenv(name, "leaked")
        env = worker.agent_env()
        for name in worker.BANNED_ENV:
            assert name not in env

    def test_git_identity_is_set(self):
        env = worker.agent_env()
        assert env["GIT_AUTHOR_NAME"] == config.AGENT_GIT_NAME
        assert env["GIT_COMMITTER_EMAIL"] == config.AGENT_GIT_EMAIL

    def test_the_check_runs_without_the_agents_git_identity(self, monkeypatch):
        """An identity in the environment overrides the -c config a test suite
        gives its own commits, so gatekeep's suite failed under gatekeep and
        nowhere else (run #33). A host-level one is stripped for the same reason."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", "somebody at the console")
        env = worker.check_env()
        for name in worker.git_identity():
            assert name not in env
        assert "PATH" in env

    def test_runs_get_no_background_shells_and_a_capped_command(self, monkeypatch):
        """Every run that timed out spent its clock polling a suite it had
        started in the background (#35, #39, #62, #66)."""
        monkeypatch.setattr(config, "RUN_BASH_SECONDS", 300)
        env = worker.agent_env()
        assert env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"
        assert env["BASH_MAX_TIMEOUT_MS"] == "300000"
        assert env["BASH_DEFAULT_TIMEOUT_MS"] == "300000"

    def test_a_stall_never_undercuts_a_permission_prompt(self, monkeypatch):
        """A question waiting on a person is silent by design."""
        monkeypatch.setattr(config, "RUN_STALL_SECONDS", 60)
        monkeypatch.setattr(config, "PROMPT_SECONDS", 600)
        assert worker.stall_seconds() > 600

    def test_the_rest_of_the_environment_survives(self, monkeypatch):
        monkeypatch.setenv("PATH_MARKER", "kept")
        assert worker.agent_env()["PATH_MARKER"] == "kept"


class TestCommandBuilding:
    def test_defaults(self):
        cmd = worker.build_command("do a thing", roles.resolve_policy(None))
        assert cmd[:4] == [config.AGENT_CLI, "-p", "do a thing", "--output-format"]
        assert "--permission-mode" in cmd
        assert "--model" not in cmd

    def test_model_is_passed_through_when_the_agent_has_one(self):
        cmd = worker.build_command("t", roles.resolve_policy(None, "claude-opus-5"))
        assert cmd[cmd.index("--model") + 1] == "claude-opus-5"

    def test_the_host_environment_is_never_inherited(self):
        """Without these three, a run loads every MCP server, plugin and skill
        configured on this machine — which is both the token bill and a path to
        the user's connected accounts."""
        cmd = worker.build_command("t", roles.resolve_policy(None))
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--setting-sources") + 1] == "project"
        assert "--disable-slash-commands" in cmd

    def test_permissions_are_never_bypassed(self):
        """Rule 7. The worktree being disposable is not a reason to loosen it."""
        cmd = worker.build_command("t", roles.resolve_policy(None))
        assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
        assert not any("bypass" in part.lower() for part in cmd)
        assert not any("dangerously" in part.lower() for part in cmd)

    def test_a_role_policy_reaches_the_command_line(self, tmp_path):
        prompt = tmp_path / "sp"
        prompt.write_text("you write specs")
        policy = dict(roles.resolve_policy(None), **{
            "slug": "spec", "system_prompt": "you write specs", "model": "sonnet",
            "effort": "medium", "tools": ["Read", "Write"],
            "disallowed_tools": ["Bash", "Task"], "max_budget_usd": 1.0,
            "restricted": True,
        })
        cmd = worker.build_command("t", policy, prompt)
        assert cmd[cmd.index("--append-system-prompt-file") + 1] == str(prompt)
        assert cmd[cmd.index("--model") + 1] == "sonnet"
        assert cmd[cmd.index("--effort") + 1] == "medium"
        assert cmd[cmd.index("--max-budget-usd") + 1] == "1.0"
        assert "--restricted" in cmd
        # Each tool is its own argv element, so a rule containing a space
        # survives intact.
        assert cmd[cmd.index("--tools") + 1:cmd.index("--tools") + 3] == ["Read", "Write"]
        i = cmd.index("--disallowedTools")
        assert cmd[i + 1:i + 3] == ["Bash", "Task"]

    def test_a_tool_rule_containing_a_space_is_one_argument(self):
        policy = dict(roles.resolve_policy(None),
                      allowed_tools=["Bash(git diff:*)", "Bash(git log:*)"])
        cmd = worker.build_command("t", policy)
        assert "Bash(git diff:*)" in cmd

    def test_task_is_always_denied(self):
        """A subagent spawn multiplies spend invisibly and escapes the budget."""
        assert "Task" in roles.resolve_policy(None)["disallowed_tools"]

    def test_every_role_option_reaches_the_command_line(self, tmp_path):
        prompt = tmp_path / "sp"
        prompt.write_text("x")
        schema = '{"type":"object"}'
        agents = '{"scout":{"description":"looks","prompt":"look around"}}'
        policy = roles.resolve_policy({
            "slug": "wide", "system_prompt": "x", "model": "sonnet",
            "effort": "ultracode", "tools": "", "allowed_tools": "",
            "disallowed_tools": "Task, WebFetch", "max_budget_usd": 2,
            "max_turns": 0, "timeout_seconds": 0, "restricted": 0,
            "write_scope": "none", "fallback_model": "haiku,opus",
            "advisor": "fable", "autocompact": "500k", "prompt_mode": "append",
            "exclude_dynamic_prompt": 1, "permission_mode": "dontAsk",
            "permission_prompts": "none", "allow_subagents": 1,
            "subagents": agents, "subagent_prompt": "be brief",
            "forward_subagent_text": 1, "json_schema": schema,
            "include_hook_events": 1, "no_session_persistence": 1})
        cmd = worker.build_command("t", policy, prompt)
        after = lambda flag: cmd[cmd.index(flag) + 1]  # noqa: E731
        assert after("--fallback-model") == "haiku,opus"
        assert after("--advisor") == "fable"
        assert after("--effort") == "ultracode"
        assert after("--autocompact") == "500k"
        assert after("--permission-mode") == "dontAsk"
        assert after("--permission-prompts") == "none"
        assert after("--agents") == agents
        assert "--append-subagent-system-prompt=be brief" in cmd
        assert after("--json-schema") == schema
        for flag in ("--exclude-dynamic-system-prompt-sections",
                     "--forward-subagent-text", "--include-hook-events",
                     "--no-session-persistence"):
            assert flag in cmd
        # Allowing subagents lifts the Task denial, and only that one.
        denied = cmd[cmd.index("--disallowedTools") + 1:]
        assert "Task" not in denied and "WebFetch" in denied

    def test_subagent_text_cannot_pose_as_a_flag(self):
        policy = dict(roles.resolve_policy(None), allow_subagents=True,
                      subagent_prompt="--dangerously-skip-permissions")
        cmd = worker.build_command("t", policy)
        assert "--dangerously-skip-permissions" not in cmd

    def test_replacing_the_prompt_uses_the_replacing_flag(self, tmp_path):
        prompt = tmp_path / "sp"
        prompt.write_text("x")
        policy = dict(roles.resolve_policy(None), system_prompt="x",
                      prompt_mode="replace", exclude_dynamic_prompt=True)
        cmd = worker.build_command("t", policy, prompt)
        assert cmd[cmd.index("--system-prompt-file") + 1] == str(prompt)
        assert "--append-system-prompt-file" not in cmd
        # The CLI ignores it beside a replaced prompt; saying it anyway would
        # read as though it did something.
        assert "--exclude-dynamic-system-prompt-sections" not in cmd

    def test_subagent_flags_need_subagents_allowed(self):
        """An old snapshot, or a hand-edited one, cannot carry them past the switch."""
        policy = dict(roles.resolve_policy(None), allow_subagents=False,
                      subagents='{"a":{"description":"d","prompt":"p"}}',
                      subagent_prompt="p", forward_subagent_text=True)
        cmd = worker.build_command("t", policy)
        for flag in ("--agents", "--append-subagent-system-prompt",
                     "--forward-subagent-text"):
            assert not any(part.startswith(flag) for part in cmd)

    def test_ultracode_without_subagents_falls_back_to_xhigh(self):
        policy = roles.resolve_policy(None, overrides={"effort": "ultracode"})
        assert policy["effort"] == "xhigh"

    @pytest.mark.parametrize("server,role,expected", [
        ("acceptEdits", "plan", "plan"),
        ("acceptEdits", "dontAsk", "dontAsk"),
        ("plan", "acceptEdits", "plan"),       # a role never loosens the server
        ("default", "acceptEdits", "default"),
        ("acceptEdits", "", "acceptEdits"),
    ])
    def test_a_role_can_only_narrow_the_permission_mode(
            self, monkeypatch, server, role, expected):
        monkeypatch.setattr(config, "PERMISSION_MODE", server)
        policy = dict(roles.resolve_policy(None), permission_mode=role)
        cmd = worker.build_command("t", policy)
        assert cmd[cmd.index("--permission-mode") + 1] == expected

    def test_a_forwarded_subagent_turn_is_not_a_turn(self):
        top = {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}
        sub = dict(top, parent_tool_use_id="toolu_1")
        assert worker.is_turn(json.dumps(top))
        assert not worker.is_turn(json.dumps(sub))

    def test_structured_output_is_kept_in_the_summary(self):
        line = json.dumps({"type": "result", "result": "",
                           "structured_output": {"verdict": "approve"}})
        text = worker.final_text(line)
        assert '"verdict": "approve"' in text
        line = json.dumps({"type": "result", "result": "done",
                           "structured_output": {"n": 1}})
        assert worker.final_text(line).startswith("done\n\n```json")


@pytest.fixture()
def stub_cli(tmp_path, monkeypatch):
    """A fake coding-agent CLI that writes a file and speaks stream-json."""
    script = tmp_path / "fake-agent"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "echo '{\"type\":\"system\",\"subtype\":\"init\",\"tools\":[\"Write\"]}'\n"
        "echo '{\"type\":\"assistant\",\"message\":{\"content\":"
        "[{\"type\":\"text\",\"text\":\"writing\"}]}}'\n"
        "printf 'made by the stub\\n' > STUB.md\n"
        "echo '{\"type\":\"result\",\"num_turns\":2,\"result\":\"Wrote STUB.md\"}'\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


class TestExecute:
    """The whole pipeline, with the LLM replaced by the stub."""

    def _queued_run(self, user, repo, agent, title="Write a stub file"):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": title}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
        return out["run"], card

    def test_run_commits_the_agents_work_onto_its_branch(
            self, user, repo, agent, stub_cli):
        run, card = self._queued_run(user, repo, agent)
        claimed = worker.claim_next()
        assert claimed is not None and claimed["id"] == run["id"]
        worker.execute(claimed)

        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["run"]["exit_code"] == 0
        assert detail["run"]["summary"] == "Wrote STUB.md"

        git_dir = (config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git")
        listed = subprocess.run(
            ["git", "--git-dir", str(git_dir), "ls-tree", "--name-only",
             run["branch"]], capture_output=True, text=True, check=True).stdout
        assert "STUB.md" in listed

    def test_the_default_branch_is_left_alone(self, user, repo, agent, stub_cli):
        git_dir = (config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git")
        before = subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", repo["default_branch"]],
            capture_output=True, text=True, check=True).stdout.strip()
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        after = subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", repo["default_branch"]],
            capture_output=True, text=True, check=True).stdout.strip()
        assert before == after

    def test_the_card_moves_to_review(self, user, repo, agent, stub_cli):
        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        board = user.get(f"/api/repos/{repo['full_name']}/board").json()
        review = next(c for c in board["columns"] if c["role"] == "review")
        moved = next(c for c in board["cards"] if c["number"] == card["number"])
        assert moved["column_id"] == review["id"]
        assert moved["branch"] == run["branch"]

    def test_events_are_streamed_into_the_run_log(self, user, repo, agent, stub_cli):
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        kinds = [e["kind"] for e in user.get(f"/api/runs/{run['id']}").json()["events"]]
        assert "tool" in kinds or "message" in kinds
        assert "commit" in kinds

    def test_worktree_is_torn_down(self, user, repo, agent, stub_cli):
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        assert not (config.WORK_DIR / f"run-{run['id']}").exists()

    def test_a_failing_cli_fails_the_run_and_returns_the_card(
            self, user, repo, agent, tmp_path, monkeypatch):
        script = tmp_path / "broken-agent"
        script.write_text("#!/usr/bin/env bash\necho 'boom' >&2\nexit 3\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())

        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "failed"
        assert detail["run"]["exit_code"] == 3

        board = user.get(f"/api/repos/{repo['full_name']}/board").json()
        backlog = next(c for c in board["columns"] if c["role"] == "backlog")
        moved = next(c for c in board["cards"] if c["number"] == card["number"])
        assert moved["column_id"] == backlog["id"], \
            "a failed run hands the card back to a person, not to the queue"

    def test_a_run_that_changes_nothing_still_succeeds(
            self, user, repo, agent, tmp_path, monkeypatch):
        script = tmp_path / "noop-agent"
        script.write_text("#!/usr/bin/env bash\n"
                          "echo '{\"type\":\"result\",\"num_turns\":1}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert "without changing any files" in detail["run"]["summary"]


def _set_verify(user, repo, command: str) -> None:
    res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                   json={"verify_cmd": command})
    assert res.status_code == 200, res.text


class TestVerifyGate:
    """A run is not done because the agent stopped. It is done because the
    repo's own check passed against what the agent committed."""

    def _queued_run(self, user, repo, agent, title="Write a stub file"):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": title}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
        return out["run"], card

    def _role_of(self, user, repo, card) -> str:
        board = user.get(f"/api/repos/{repo['full_name']}/board").json()
        found = next(c for c in board["cards"] if c["number"] == card["number"])
        roles = {c["id"]: c["role"] for c in board["columns"]}
        return roles[found["column_id"]]

    def test_a_passing_check_sends_the_card_to_review(
            self, user, repo, agent, stub_cli):
        _set_verify(user, repo, "true")
        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())

        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "succeeded"
        assert detail["verify_status"] == "passed"
        assert detail["verify_exit_code"] == 0
        assert self._role_of(user, repo, card) == "review"

    def test_the_check_sees_no_git_identity(self, user, repo, agent, stub_cli):
        """The repository's check decides who its own commits are by."""
        _set_verify(user, repo, 'test -z "$GIT_AUTHOR_NAME$GIT_COMMITTER_EMAIL"')
        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["verify_status"] == "passed", detail
        assert self._role_of(user, repo, card) == "review"

    def test_a_failing_check_keeps_the_card_out_of_review(
            self, user, repo, agent, stub_cli):
        _set_verify(user, repo, "exit 7")
        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())

        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["verify_status"] == "failed"
        assert detail["verify_exit_code"] == 7
        # The CLI itself succeeded: exit_code stays the agent's, never verify's.
        assert detail["exit_code"] == 0
        assert self._role_of(user, repo, card) == "backlog", \
            "a rejected card waits for a person; 'ready' would mean it is queued"

    def test_a_rejected_branch_is_still_there_to_look_at(
            self, user, repo, agent, stub_cli):
        _set_verify(user, repo, "exit 1")
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        git_dir = (config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git")
        listed = subprocess.run(
            ["git", "--git-dir", str(git_dir), "ls-tree", "--name-only",
             run["branch"]], capture_output=True, text=True, check=True).stdout
        assert "STUB.md" in listed, "failing the check must never discard the work"

    def test_no_verify_command_records_skipped_and_still_reviews(
            self, user, repo, agent, stub_cli):
        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "succeeded"
        assert detail["verify_status"] == "skipped"
        assert detail["verify_exit_code"] is None
        assert self._role_of(user, repo, card) == "review"

    def test_a_run_that_changes_nothing_skips_the_check(
            self, user, repo, agent, tmp_path, monkeypatch):
        _set_verify(user, repo, "exit 9")          # would fail if it ever ran
        script = tmp_path / "noop-agent"
        script.write_text("#!/usr/bin/env bash\n"
                          "echo '{\"type\":\"result\",\"num_turns\":1}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "succeeded"
        assert detail["verify_status"] == "skipped"
        assert self._role_of(user, repo, card) == "review"

    def test_a_failing_cli_never_reaches_the_check(
            self, user, repo, agent, tmp_path, monkeypatch):
        _set_verify(user, repo, "exit 9")
        script = tmp_path / "broken-agent"
        script.write_text("#!/usr/bin/env bash\nexit 3\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["exit_code"] == 3
        assert detail["verify_status"] == "", "verify was never reached"
        assert self._role_of(user, repo, card) == "backlog", \
            "the work never happened, so the card is back with the person"

    def test_the_check_runs_inside_the_worktree(self, user, repo, agent, stub_cli):
        """STUB.md exists only in the run's worktree, nowhere else."""
        _set_verify(user, repo, "test -f STUB.md")
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["verify_status"] == "passed"

    def test_api_keys_are_stripped_from_the_check_too(
            self, user, repo, agent, stub_cli, monkeypatch):
        """Rule 5 covers every process the worker starts, not just the CLI."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "leaked")
        _set_verify(user, repo, 'test -z "$ANTHROPIC_API_KEY"')
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["verify_status"] == "passed", \
            "the API key reached the verify command"

    def test_a_hanging_check_is_killed(self, user, repo, agent, stub_cli, monkeypatch):
        """The wall-clock assertion is the point. `sh -c "sleep 30"` is two
        processes, so plain proc.kill() would leave the sleep holding the pipe:
        every status assertion below would still pass, thirty seconds later."""
        monkeypatch.setattr(config, "VERIFY_TIMEOUT_SECONDS", 1)
        _set_verify(user, repo, "sleep 30")
        run, card = self._queued_run(user, repo, agent)

        started = time.monotonic()
        worker.execute(worker.claim_next())
        elapsed = time.monotonic() - started

        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["verify_status"] == "timeout"
        assert detail["verify_exit_code"] == 124
        assert self._role_of(user, repo, card) == "backlog"
        assert elapsed < 15, (
            f"took {elapsed:.1f}s — the process group was not killed, "
            "only the shell was")

    def test_a_noisy_check_does_not_flood_the_run_log(
            self, user, repo, agent, stub_cli):
        _set_verify(user, repo, "seq 1 5000")
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        events = user.get(f"/api/runs/{run['id']}").json()["events"]
        verify = [e for e in events if e["kind"] == "verify"]
        assert len(verify) <= 4, "output is summarised, not streamed line by line"
        joined = "\n".join(e["message"] for e in verify)
        assert "lines omitted" in joined
        # A bound on content, not just on event count: raising HEAD/TAIL to 400
        # and 600 would keep the count at 4 and still flood the page.
        budget = worker.VERIFY_HEAD_LINES + worker.VERIFY_TAIL_LINES + 10
        assert len(joined.splitlines()) <= budget

    def test_a_worker_crash_is_not_reported_as_a_failed_check(
            self, user, repo, agent, stub_cli, monkeypatch):
        """'the worker broke' and 'your tests failed' are different claims, and
        this feature exists to draw exactly that distinction."""
        _set_verify(user, repo, "true")
        monkeypatch.setattr(worker, "commit_worktree",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["verify_status"] == "error"
        assert detail["verify_status"] != "failed", \
            "a broken worker must not accuse the repository's test suite"

    def test_the_run_log_never_echoes_the_verify_command(
            self, user, repo, agent, stub_cli):
        """run_events is readable through GET /api/runs/{id} by any token the
        owner minted, so echoing the command there would undo the owner-only
        gating on repo_json. This has to run a real gate to mean anything."""
        secret = "/home/someone/private/run-the-checks.sh"
        _set_verify(user, repo, f"true # {secret}")
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())

        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["verify_status"] == "passed", "the gate must have run"
        assert any(e["kind"] == "verify" for e in detail["events"]), \
            "there must be verify events for this assertion to be about anything"
        assert secret not in json.dumps(detail["events"])

    def test_a_check_that_cannot_start_is_an_error_not_a_verdict(
            self, user, repo, agent, stub_cli, monkeypatch):
        _set_verify(user, repo, "true")
        run, _ = self._queued_run(user, repo, agent)

        # Patched only now: subprocess.run() resolves Popen through this same
        # module attribute, so patching it earlier would break git in dispatch.
        def no_fork(*a, **kw):
            raise OSError("cannot allocate memory")
        monkeypatch.setattr(worker.subprocess, "Popen", no_fork)

        status, code = worker.run_verify(run["id"], config.WORK_DIR, "true")
        assert status == "error", "a check that never started has judged nothing"
        assert code is None

    def test_a_crash_in_the_error_handler_still_closes_the_run(
            self, user, repo, agent, stub_cli, monkeypatch):
        """The handler opens its own DB connections, so it can fail too. A run
        left at 'running' is never retried and never seen again."""
        _set_verify(user, repo, "true")
        monkeypatch.setattr(worker, "commit_worktree",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        monkeypatch.setattr(worker, "land_card",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))
        run, _ = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        with cursor() as conn:
            row = conn.execute("SELECT status FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
        assert row["status"] == "failed", "the run was stranded at 'running'"

    def test_a_worker_error_never_strands_the_run(
            self, user, repo, agent, stub_cli, monkeypatch):
        """Without the except in execute(), this run sits at 'running' forever:
        _loop swallows the exception and claim_next only ever takes 'queued'."""
        def boom(*a, **kw):
            raise RuntimeError("disk fell over")
        monkeypatch.setattr(worker, "commit_worktree", boom)

        run, card = self._queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert "disk fell over" in detail["summary"]
        assert self._role_of(user, repo, card) == "backlog"




class TestTheWorkerCanAlwaysStop:
    """Three ways a run has to be stoppable, none of which worked before.

    All of them share one cause: the old loop iterated stdout directly, so
    every check lived behind "the CLI said something". A process that goes
    quiet was therefore unstoppable, and the worker is single-threaded — one
    stuck run meant no run ever again.
    """

    def _stub(self, tmp_path, monkeypatch, body: str, name: str):
        script = tmp_path / name
        script.write_text("#!/usr/bin/env bash\n" + body)
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))
        return script

    def _run(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "hang"}).json()
        return user.post(f"{base}/cards/{card['number']}/dispatch",
                         json={"agent_id": agent["id"]}).json()["run"]

    def test_a_silently_hung_cli_is_killed_at_the_deadline(
            self, user, repo, agent, tmp_path, monkeypatch):
        """The one that mattered: no output at all, so the old code never
        reached its own deadline check."""
        self._stub(tmp_path, monkeypatch, "sleep 120\n", "hung-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 2)
        run = self._run(user, repo, agent)
        started = time.time()
        worker.execute(worker.claim_next())
        elapsed = time.time() - started

        assert elapsed < 30, "the deadline did not fire on a silent process"
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["exit_code"] == worker.EXIT_TIMEOUT

    def test_a_run_that_goes_quiet_mid_work_is_stopped_as_stalled(
            self, user, repo, agent, tmp_path, monkeypatch):
        """Talking at first, then nothing: a command waiting on something that
        never finishes. Stopped at the stall limit, well before the deadline,
        with its own reason."""
        self._stub(tmp_path, monkeypatch,
                   "echo '{\"type\":\"system\",\"subtype\":\"init\"}'\n"
                   "sleep 120\n", "stalling-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 120)
        monkeypatch.setattr(worker, "stall_seconds", lambda: 2)
        run = self._run(user, repo, agent)
        started = time.time()
        worker.execute(worker.claim_next())

        assert time.time() - started < 30
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["exit_code"] == worker.EXIT_STALLED
        cause, _ = worker.diagnose(worker.EXIT_STALLED)
        assert "printed nothing" in cause

    def test_the_whole_process_group_dies_not_just_the_shell(
            self, user, repo, agent, tmp_path, monkeypatch):
        """A stub that backgrounds a child: killing only the shell leaves the
        child holding the worktree open."""
        self._stub(tmp_path, monkeypatch,
                   "sleep 120 &\necho $! > child.pid\nwait\n", "forking-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 2)
        self._run(user, repo, agent)
        worker.execute(worker.claim_next())
        # The worktree is gone by now, so read the pid from where it landed.
        leftovers = list(config.WORK_DIR.glob("run-*/child.pid"))
        for pid_file in leftovers:                # pragma: no cover - cleanup path
            pid = int(pid_file.read_text().strip())
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)

    def test_a_noisy_stderr_does_not_deadlock(
            self, user, repo, agent, tmp_path, monkeypatch):
        """stderr was only read after the process exited, so anything past a
        pipe buffer (~64KB) blocked both sides forever."""
        self._stub(tmp_path, monkeypatch,
                   "for i in $(seq 1 4000); do\n"
                   "  echo 'noisy warning line that is reasonably long' >&2\n"
                   "done\n"
                   "echo '{\"type\":\"result\",\"result\":\"done\"}'\n",
                   "noisy-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 30)
        run = self._run(user, repo, agent)
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "succeeded", "the worker deadlocked on stderr"
        assert detail["exit_code"] == 0

    def test_stopping_a_run_actually_kills_it(
            self, user, repo, agent, tmp_path, monkeypatch):
        """`worker.TERMINAL` was declared and never referenced: Stop flipped the
        database row while the CLI ran happily to completion."""
        self._stub(tmp_path, monkeypatch, "sleep 60\n", "long-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 120)
        run = self._run(user, repo, agent)
        claimed = worker.claim_next()

        def press_stop():
            time.sleep(1.5)
            user.post(f"/api/runs/{run['id']}/deny")

        threading.Thread(target=press_stop, daemon=True).start()
        started = time.time()
        worker.execute(claimed)
        assert time.time() - started < 30, "Stop did not reach the process"
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["exit_code"] == worker.EXIT_CANCELLED

    def test_a_stopped_run_frees_the_repository_for_the_next(
            self, user, repo, agent, tmp_path, monkeypatch):
        """claim_next skips a repository at its repo slot cap, so a stop that
        left the row at 'running' would park every card behind it."""
        monkeypatch.setattr(config, "REPO_SLOTS", 1)
        self._stub(tmp_path, monkeypatch, "sleep 60\n", "long-agent")
        monkeypatch.setattr(config, "RUN_TIMEOUT_SECONDS", 120)
        first = self._run(user, repo, agent)
        second = self._run(user, repo, agent)
        claimed = worker.claim_next()
        assert claimed["id"] == first["id"]
        assert worker.claim_next() is None, "the repo is at its slot cap"

        def press_stop():
            time.sleep(1.5)
            user.post(f"/api/runs/{first['id']}/deny")

        threading.Thread(target=press_stop, daemon=True).start()
        worker.execute(claimed)
        detail = user.get(f"/api/runs/{first['id']}").json()["run"]
        assert detail["status"] == "cancelled"
        following = worker.claim_next()
        assert following is not None and following["id"] == second["id"]

    def test_the_turn_budget_stops_a_rambling_run(
            self, user, repo, agent, tmp_path, monkeypatch):
        """There is no --max-turns in the CLI, so the worker counts turns
        itself. Without it a role's only bound is wall clock and dollars."""
        self._stub(tmp_path, monkeypatch,
                   "for i in $(seq 1 50); do\n"
                   "  echo '{\"type\":\"assistant\",\"message\":{\"content\":"
                   "[{\"type\":\"text\",\"text\":\"thinking\"}]}}'\n"
                   "  sleep 0.2\n"
                   "done\n", "rambling-agent")
        run = self._run(user, repo, agent)
        claimed = worker.claim_next()
        policy = dict(roles.resolve_policy(None), max_turns=3)
        monkeypatch.setattr(roles, "policy_for_run", lambda _run: policy)

        worker.execute(claimed)
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["exit_code"] == worker.EXIT_TURNS

    def test_the_turn_budget_stops_the_run_on_the_turn_not_after_it(
            self, user, repo, agent, tmp_path, monkeypatch):
        """A run that never goes quiet used to run its whole budget past the
        line: the check lived on the idle tick, and a CLI that keeps talking
        never gives one. The budget is a bound only if it is checked on the
        turn that crosses it."""
        self._stub(tmp_path, monkeypatch,
                   "for i in $(seq 1 40); do\n"
                   "  echo '{\"type\":\"assistant\",\"message\":{\"content\":"
                   "[{\"type\":\"text\",\"text\":\"turn '$i'\"}]}}'\n"
                   "  sleep 0.1\n"
                   "done\n", "chatty-agent")
        run = self._run(user, repo, agent)
        claimed = worker.claim_next()
        policy = dict(roles.resolve_policy(None), max_turns=3)
        monkeypatch.setattr(roles, "policy_for_run", lambda _run: policy)

        worker.execute(claimed)
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["exit_code"] == worker.EXIT_TURNS
        spoken = [e for e in detail["events"] if e["kind"] == "message"]
        assert len(spoken) <= 4, f"{len(spoken)} turns got through a budget of 3"


class TestAccounting:
    def test_what_a_run_cost_is_recorded_not_just_logged(
            self, user, repo, agent, tmp_path, monkeypatch):
        """The result event carried all of this already; it was formatted into
        a log string and thrown away."""
        script = tmp_path / "costly-agent"
        script.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'x\\n' > OUT.md\n"
            "echo '{\"type\":\"result\",\"result\":\"ok\",\"num_turns\":7,"
            "\"total_cost_usd\":0.1234,\"duration_ms\":4321,"
            "\"usage\":{\"input_tokens\":10,\"cache_read_input_tokens\":900,"
            "\"cache_creation_input_tokens\":90,\"output_tokens\":42}}'\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "spend"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())

        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["cost_usd"] == pytest.approx(0.1234)
        assert detail["num_turns"] == 7
        assert detail["cache_read_tokens"] == 900
        assert detail["cache_write_tokens"] == 90
        assert detail["duration_ms"] == 4321
        assert detail["input_tokens"] == 1000, "cache reads are most of the input"
        assert detail["output_tokens"] == 42

    def test_an_unreported_cost_stays_null_rather_than_zero(
            self, user, repo, agent, stub_cli):
        """'did not say' and 'cost nothing' are different facts. Rounding the
        first into the second understates every report built on it."""
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "quiet"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["cost_usd"] is None
        assert detail["num_turns"] == 2      # the stub does report this one

class TestOrphanReconciliation:
    """A run left 'running' by a dead process is invisible forever: claim_next
    only takes 'queued'. deploy/gatekeep.service restarts on failure, so this is a
    thing that happens, not a thing that might."""

    def test_a_run_orphaned_by_a_restart_is_closed(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "orphan"}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
        run_id = out["run"]["id"]
        claimed = worker.claim_next()          # marks it 'running'
        assert claimed["id"] == run_id
        # ...and now the process "dies" without execute() ever returning.

        assert worker.reconcile_orphans() >= 1

        detail = user.get(f"/api/runs/{run_id}").json()["run"]
        assert detail["status"] == "failed"
        assert detail["verify_status"] == "error"
        assert "stopped before this run finished" in detail["summary"]

    def test_reconciliation_leaves_queued_runs_alone(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "still waiting"}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
        worker.reconcile_orphans()
        assert user.get(f"/api/runs/{out['run']['id']}").json()["run"]["status"] == "queued"


class TestClaiming:
    def test_claim_takes_one_run_and_marks_it_running(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "claimable"}).json()
        user.post(f"{base}/cards/{card['number']}/dispatch",
                  json={"agent_id": agent["id"]})
        claimed = worker.claim_next()
        assert claimed is not None
        with cursor() as conn:
            row = conn.execute("SELECT status FROM agent_runs WHERE id=?",
                               (claimed["id"],)).fetchone()
        assert row["status"] == "running"

    def test_a_run_is_never_claimed_twice(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "once"}).json()
        user.post(f"{base}/cards/{card['number']}/dispatch",
                  json={"agent_id": agent["id"]})
        first, second = worker.claim_next(), worker.claim_next()
        assert first is not None and second is None

    def test_runs_awaiting_approval_are_not_claimed(
            self, user, repo, agent, agent_token, as_agent):
        base = f"/api/repos/{repo['full_name']}/board"
        token = agent_token(["board:write", "runs:write"])
        card = user.post(f"{base}/cards", json={"title": "gated"}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]},
                        headers=as_agent(token)).json()
        assert out["run"]["status"] == "awaiting_approval"
        assert worker.claim_next() is None


class TestDiagnosis:
    """A failed run says why in one sentence and what to try in another —
    gatekeep's sentences, from what it recorded, so they can go to a phone."""

    @pytest.mark.parametrize("args, word", [
        ((3, "", None, {}), "code 3"),
        ((worker.EXIT_TIMEOUT, "", None, {}), "out of time"),
        ((worker.EXIT_TURNS, "", None, {}), "turn budget"),
        ((1, "", None, {"subtype": "error_max_budget_usd"}), "$2.00 budget"),
        ((1, "", None, {"subtype": "error_max_turns"}), "turn budget"),
        ((0, "failed", 7, {}), "exit 7"),
        ((0, "timeout", 124, {}), "did not finish"),
        ((0, "error", None, {}), "could not be started"),
        ((None, "", None, {}), "could not be started"),
    ])
    def test_every_failure_has_a_cause_and_a_fix(self, args, word):
        cause, fix = worker.diagnose(*args, budget=2.0)
        assert word in cause, cause
        for sentence in (cause, fix):
            assert sentence.endswith(".") and len(sentence) <= worker.SENTENCE + 1

    def test_the_checks_verdict_beats_the_exit_code(self):
        cause, _ = worker.diagnose(3, "failed", 7, {"subtype": "error_max_budget_usd"})
        assert "check failed" in cause

    def test_a_long_cause_is_cut_not_dropped(self):
        assert worker._sentence("x" * 500).endswith("….")
        assert len(worker._sentence("x" * 500)) == worker.SENTENCE + 1

    def _run(self, user, repo, agent, tmp_path, monkeypatch, body):
        script = tmp_path / "agent"
        script.write_text("#!/usr/bin/env bash\n" + body)
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "diagnose me"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())
        return user.get(f"/api/runs/{run['id']}").json()

    def test_a_budget_exhausted_run_is_named_as_such(
            self, user, repo, agent, tmp_path, monkeypatch):
        """Runs 48 and 53 of the dogfood week ended 'exited with code 1'. The
        CLI had said exactly what happened on its result event."""
        detail = self._run(
            user, repo, agent, tmp_path, monkeypatch,
            "echo '{\"type\":\"result\",\"subtype\":\"error_max_budget_usd\","
            "\"is_error\":true,\"total_cost_usd\":2.07,\"num_turns\":27}'\nexit 1\n")
        run = detail["run"]
        assert run["status"] == "failed" and run["exit_code"] == 1
        assert run["fail_reason"] == "The agent hit its $5.00 budget before it finished."
        assert run["fail_fix"].startswith("Raise the role's budget")
        assert run["cost_usd"] == 2.07
        assert any(e["message"].startswith(run["fail_reason"]) for e in detail["events"])

    def test_a_succeeded_run_carries_no_diagnosis(self, user, repo, agent, stub_cli):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "fine"}).json()
        run = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()["run"]
        worker.execute(worker.claim_next())
        run = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert run["status"] == "succeeded"
        assert run["fail_reason"] == "" and run["fail_fix"] == ""

    def test_a_setup_that_never_started_the_agent_says_so(
            self, user, repo, agent, tmp_path, monkeypatch):
        res = user.put(f"/api/repos/{repo['full_name']}/setup-cmd",
                       json={"setup_cmd": "exit 4"})
        assert res.status_code == 200, res.text
        run = self._run(user, repo, agent, tmp_path, monkeypatch, "exit 0\n")["run"]
        assert "setup command did not pass" in run["fail_reason"]
        assert "never started" in run["fail_reason"]
        assert "setup command" in run["fail_fix"]
