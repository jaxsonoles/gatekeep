"""The permission relay: a tool the mode does not cover asks a person.

The CLI is stood in for by a script that does what Claude Code does with
`--permission-prompt-tool`: it starts the MCP server named in --mcp-config,
speaks MCP to it over stdio, calls `approve`, and acts on the answer. The
relay under test is the real one, talking to the real API on the test client;
what is faked is only the model. Nothing here reaches a real CLI.
"""
from __future__ import annotations

import json
import stat
import threading
import time
import uuid

import pytest

from gatekeep import autoapprove, config, relay, worker
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor

from test_pipeline import drain, open_issue, send  # noqa: E402
from test_notify import _buttons, bot, configured, linked  # noqa: E402,F401
from faketelegram import callback  # noqa: E402
from gatekeep import notify  # noqa: E402


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


# A CLI that asks before it writes. It is Python because it has to speak MCP;
# the stream-json it prints is the same shape the bash stubs print.
ASKING_CLI = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
assert "--strict-mcp-config" in args
cfg = json.load(open(args[args.index("--mcp-config") + 1]))
assert args[args.index("--permission-prompt-tool") + 1] == "mcp__gatekeep__approve"
server = cfg["mcpServers"]["gatekeep"]
env = dict(os.environ); env.update(server["env"])
proc = subprocess.Popen([server["command"], *server["args"]], env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def call(method, params=None, msg_id=1):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method,
                                 "params": params or {}}) + "\n"); proc.stdin.flush()
    return json.loads(proc.stdout.readline())
init = call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "fake-claude", "version": "0"}})
assert init["result"]["serverInfo"]["name"] == "gatekeep"
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
proc.stdin.flush()
tools = call("tools/list", msg_id=2)["result"]["tools"]
assert tools[0]["name"] == "approve"
print(json.dumps({"type": "system", "subtype": "init", "tools": ["Bash"]}), flush=True)
answer = call("tools/call", {"name": "approve", "arguments": {
    "tool_name": "Bash", "input": {"command": "touch ALLOWED.txt"}, "tool_use_id": "t1"}},
    msg_id=3)
decision = json.loads(answer["result"]["content"][0]["text"])
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "text", "text": "decision: " + decision["behavior"]}]}}), flush=True)
if decision["behavior"] == "allow":
    open("ALLOWED.txt", "w").write("allowed\n")
print(json.dumps({"type": "result", "result": "asked and " + decision["behavior"]
                  + (": " + decision.get("message", "") if decision["behavior"] == "deny" else "")}),
      flush=True)
proc.stdin.close(); proc.wait(timeout=10)
'''


@pytest.fixture()
def asking_cli(tmp_path, monkeypatch):
    script = tmp_path / "asking-claude"
    script.write_text(ASKING_CLI)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


def _asking_cli_for(tmp_path, monkeypatch, command: str):
    """The same stub, asking about an arbitrary Bash command instead of the
    touch it asks about by default — for driving a call through
    auto-approval instead of a person."""
    script = tmp_path / "asking-claude"
    script.write_text(ASKING_CLI.replace(
        '"command": "touch ALLOWED.txt"', '"command": ' + json.dumps(command)))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


@pytest.fixture()
def relay_here(monkeypatch, client):
    """Point the relay at the test client's app rather than a real port: the
    relay speaks HTTP, so it gets a loopback server that serves this app."""
    import socket
    import uvicorn
    from gatekeep.main import app

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    monkeypatch.setattr(config, "HOST", "127.0.0.1")
    monkeypatch.setattr(config, "PORT", port)
    monkeypatch.setattr(config, "PROMPT_RELAY", True)
    monkeypatch.setattr(config, "HOST_PYTHON", __import__("sys").executable)
    yield port
    server.should_exit = True
    thread.join(timeout=5)


def _start(user, repo, agent):
    issue = open_issue(user, repo, "ask before you touch")
    run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
    claimed = worker.claim_next()
    thread = threading.Thread(target=worker.execute, args=(claimed,), daemon=True)
    thread.start()
    return run, thread, issue


def _wait_for_prompt(user, run_id, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        got = user.get(f"/api/runs/{run_id}").json()
        if got["prompts"]:
            return got["prompts"][0]
        time.sleep(0.2)
    raise AssertionError("no prompt arrived")


class TestAPersonAnswers:
    def test_allow_lets_the_call_go_ahead(self, user, repo, agent, asking_cli, relay_here):
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        assert prompt["tool_name"] == "Bash"
        assert "touch ALLOWED.txt" in prompt["input"]
        res = user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow")
        assert res.status_code == 200, res.text
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["run"]["summary"] == "asked and allow"
        assert detail["run"]["relay_token"] == "", "the token dies with the run"
        assert detail["prompts"] == []
        messages = [e["message"] for e in detail["events"] if e["kind"] == "prompt"]
        assert any("waiting for you" in m for m in messages)
        assert any("allowed by tester" in m for m in messages)
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "run.prompt.allow" and e["actor_kind"] == "user"
                   for e in feed)
        # The file was written, so the branch carries it.
        compare = user.get(f"/api/repos/{repo['full_name']}/compare"
                           f"?base={repo['default_branch']}&head={run['branch']}").json()
        assert any(f["path"] == "ALLOWED.txt" for f in compare["files"])

    def test_deny_stops_the_call_and_says_so(self, user, repo, agent, asking_cli, relay_here):
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        assert user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/deny").status_code == 200
        thread.join(timeout=30)
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["summary"].startswith("asked and deny")
        assert "the owner said no" in detail["run"]["summary"]
        compare = user.get(f"/api/repos/{repo['full_name']}/compare"
                           f"?base={repo['default_branch']}&head={run['branch']}")
        assert compare.status_code in (200, 400)
        if compare.status_code == 200:
            assert not any(f["path"] == "ALLOWED.txt" for f in compare.json()["files"])

    def test_nobody_answering_is_a_deny_as_it_always_was(
            self, user, repo, agent, asking_cli, relay_here, monkeypatch):
        monkeypatch.setattr(config, "PROMPT_SECONDS", 2)
        run, thread, _ = _start(user, repo, agent)
        _wait_for_prompt(user, run["id"])
        thread.join(timeout=40)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert "nobody answered" in detail["run"]["summary"]
        assert detail["prompts"] == [], "the question closed with the wait"
        assert any("denied" in e["message"] for e in detail["events"] if e["kind"] == "prompt")

    def test_an_answer_is_one_call_never_the_policy(self, user, repo, agent, asking_cli, relay_here):
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow")
        thread.join(timeout=30)
        policy = json.loads(user.get(f"/api/runs/{run['id']}").json()["run"]["run_policy"])
        assert "Bash" not in (policy.get("allowed_tools") or [])


class TestWhoMayAnswer:
    def test_a_token_may_not_and_a_stranger_sees_nothing(
            self, user, repo, agent, agent_token, as_agent, second_user, asking_cli, relay_here):
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        token = agent_token(list(ALL_SCOPES))
        assert user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow",
                         headers=as_agent(token)).status_code == 403
        assert second_user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow"
                                ).status_code == 404
        assert second_user.get(f"/api/runs/{run['id']}").status_code == 404
        user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/deny")
        thread.join(timeout=30)

    def test_the_relay_token_asks_and_never_answers(
            self, user, repo, agent, asking_cli, relay_here):
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        with cursor() as conn:
            token = conn.execute("SELECT relay_token FROM agent_runs WHERE id=?",
                                 (run["id"],)).fetchone()["relay_token"]
        assert token
        head = {"X-Gatekeep-Relay": token}
        # The token reads its own answer, and nothing more.
        assert user.get(f"/api/relay/{run['id']}/prompts/{prompt['id']}",
                        headers=head).status_code == 200
        assert user.get(f"/api/relay/{run['id']}/prompts/{prompt['id']}",
                        headers={"X-Gatekeep-Relay": "wrong"}).status_code == 404
        assert user.get(f"/api/relay/{run['id']}/prompts/{prompt['id']}").status_code == 404
        user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/deny")
        thread.join(timeout=30)
        # And it is gone once the run is.
        assert user.post(f"/api/relay/{run['id']}/prompts",
                         json={"tool_name": "Bash", "input": {}},
                         headers=head).status_code == 404

    def test_a_finished_run_cannot_be_asked_for(self, user, repo, agent, coder_cli_here):
        issue = open_issue(user, repo, "done")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["prompts"] == []


@pytest.fixture()
def coder_cli_here(tmp_path, monkeypatch):
    from test_pipeline import _cli
    return _cli(tmp_path, monkeypatch,
                "printf 'x\\n' > OUT.md\n"
                "echo '{\"type\":\"result\",\"result\":\"done\"}'\n", "coder")


class TestTheCommandLine:
    def test_the_relay_is_the_whole_mcp_world(self, tmp_path):
        cfg = tmp_path / "mcp.json"
        cfg.write_text(worker.relay_config(7, "tok"))
        cmd = worker.build_command("task", {}, None, cfg)
        assert "--strict-mcp-config" in cmd
        assert cmd[cmd.index("--mcp-config") + 1] == str(cfg)
        assert cmd[cmd.index("--permission-prompt-tool") + 1] == relay.PROMPT_TOOL
        loaded = json.loads(cfg.read_text())
        server = loaded["mcpServers"]["gatekeep"]
        assert server["env"]["GATEKEEP_RELAY_TOKEN"] == "tok"
        assert server["env"]["GATEKEEP_RELAY_RUN"] == "7"
        assert server["args"][0] == "-I", "an isolated interpreter, like hostside"

    def test_off_means_no_relay_at_all(self, user, repo, agent, monkeypatch, tmp_path):
        monkeypatch.setattr(config, "PROMPT_RELAY", False)
        seen = {}
        real = worker.build_command

        def spy(task, policy, prompt_file=None, mcp_config=None):
            seen["mcp"] = mcp_config
            return real(task, policy, prompt_file, mcp_config)
        monkeypatch.setattr(worker, "build_command", spy)
        from test_pipeline import _cli
        _cli(tmp_path, monkeypatch, "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n", "plain")
        issue = open_issue(user, repo, "no relay")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        drain()
        assert seen["mcp"] is None
        with cursor() as conn:
            assert conn.execute("SELECT relay_token FROM agent_runs WHERE id=?",
                                (run["id"],)).fetchone()["relay_token"] == ""

    def test_the_relay_itself_needs_nothing_but_the_standard_library(self):
        import ast
        from pathlib import Path
        tree = ast.parse(Path(relay.__file__).read_text())
        mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree)
                if isinstance(n, ast.Import)}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom) and n.module}
        assert "gatekeep" not in mods
        import sys
        assert all(m in sys.stdlib_module_names for m in mods), mods


class TestFromThePhone:
    def test_the_message_names_the_tool_and_carries_deny_only(
            self, linked, bot, repo, agent, asking_cli, relay_here):
        """Rule 20: never the agent's words. The command stays on the page;
        the phone gets the tool's name, a link, and Deny."""
        res = linked.patch("/api/notify", json={"events": {"prompt": True}})
        assert res.status_code == 200, res.text
        run, thread, _ = _start(linked, repo, agent)
        prompt = _wait_for_prompt(linked, run["id"])
        assert notify.deliver() >= 1
        sent = bot.last()
        assert "Waiting on a tool" in sent["text"]
        assert "Bash" in sent["text"]
        assert "ALLOWED" not in sent["text"], "the call itself never leaves the page"
        assert _buttons(sent) == ["Deny", "Open in gatekeep"]
        data = sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        assert data.startswith("r:")

        bot.push(callback(data, user_id=777))
        notify.poll_once()
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = linked.get(f"/api/runs/{run['id']}").json()
        assert "denied from the phone" in detail["run"]["summary"]
        assert any("via telegram" in e["message"]
                   for e in detail["events"] if e["kind"] == "prompt")
        feed = linked.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "run.prompt.deny" and "telegram" in e["detail"]
                   for e in feed)
        # The message was rewritten and its button is spent.
        with cursor() as conn:
            live = conn.execute(
                "SELECT COUNT(*) AS n FROM notify_actions WHERE prompt_id=? AND used_at IS NULL",
                (prompt["id"],)).fetchone()["n"]
        assert live == 0

    def test_the_wrong_phone_gets_nothing(
            self, linked, bot, repo, agent, asking_cli, relay_here):
        linked.patch("/api/notify", json={"events": {"prompt": True}})
        run, thread, _ = _start(linked, repo, agent)
        prompt = _wait_for_prompt(linked, run["id"])
        notify.deliver()
        data = bot.last()["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        bot.push(callback(data, user_id=999))
        notify.poll_once()
        assert linked.get(f"/api/runs/{run['id']}").json()["prompts"], "still open"
        linked.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/deny")
        thread.join(timeout=30)


class TestAutoApproval:
    def test_the_switch_is_not_a_blanket_bypass(
            self, user, repo, agent, asking_cli, relay_here):
        """ASKING_CLI's own call, `Bash(touch ALLOWED.txt)`, is not on the
        safe list — the switch on still opens a prompt and still waits."""
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_approve": True})
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        assert prompt["tool_name"] == "Bash"
        user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow")
        thread.join(timeout=30)
        assert not thread.is_alive()

    def test_a_safe_call_finishes_with_no_human_answer(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_approve": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["run"]["summary"] == "asked and allow"
        assert detail["prompts"] == [], "never open, never shown as waiting"
        messages = [e["message"] for e in detail["events"] if e["kind"] == "prompt"]
        assert any("allowed automatically" in m for m in messages)
        assert not any("waiting for you" in m for m in messages)

    def test_the_same_call_still_blocks_with_the_switch_off(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        prompt = _wait_for_prompt(user, run["id"])
        user.post(f"/api/runs/{run['id']}/prompts/{prompt['id']}/allow")
        thread.join(timeout=30)
        assert not thread.is_alive()

    def test_the_activity_feed_carries_it_and_not_as_a_user(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_approve": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        entry = next(e for e in feed if e["action"] == "run.prompt.auto")
        assert entry["actor_kind"] != "user"

    def test_answering_it_afterwards_is_409(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_approve": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        with cursor() as conn:
            pid = conn.execute("SELECT id FROM run_prompts WHERE run_id=?",
                               (run["id"],)).fetchone()["id"]
        res = user.post(f"/api/runs/{run['id']}/prompts/{pid}/allow")
        assert res.status_code == 409


class TestAutoMode:
    def test_the_switch_is_a_blanket_bypass(
            self, user, repo, agent, asking_cli, relay_here):
        """auto_mode settles even ASKING_CLI's own call, `Bash(touch
        ALLOWED.txt)` — not on the safe list — with no human answer and no
        open prompt."""
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_mode": True})
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded"
        assert detail["run"]["summary"] == "asked and allow"
        assert detail["prompts"] == [], "never open, never shown as waiting"

    def test_a_safe_listed_call_is_settled_too_and_worded_as_auto_mode(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        """auto_mode is a superset: a call the safe list would also have
        allowed is still settled through auto_mode, and the run's events
        name it, not the safe list."""
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_mode": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["prompts"] == []
        messages = [e["message"] for e in detail["events"] if e["kind"] == "prompt"]
        assert any("auto mode is on" in m for m in messages)
        assert not any("matched the safe list" in m for m in messages)

    def test_auto_approve_off_and_auto_mode_on_still_never_asks(
            self, user, repo, agent, asking_cli, relay_here):
        """The two settings are independent."""
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_approve": False, "auto_mode": True})
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        assert not thread.is_alive()
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["prompts"] == []

    def test_the_activity_feed_carries_it_and_not_as_a_user(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_mode": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        entry = next(e for e in feed if e["action"] == "run.prompt.auto_mode")
        assert entry["actor_kind"] != "user"

    def test_answering_it_afterwards_is_409(
            self, user, repo, agent, tmp_path, monkeypatch, relay_here):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_mode": True})
        _asking_cli_for(tmp_path, monkeypatch, "git status")
        run, thread, _ = _start(user, repo, agent)
        thread.join(timeout=30)
        with cursor() as conn:
            pid = conn.execute("SELECT id FROM run_prompts WHERE run_id=?",
                               (run["id"],)).fetchone()["id"]
        res = user.post(f"/api/runs/{run['id']}/prompts/{pid}/allow")
        assert res.status_code == 409

    def test_prompt_relay_off_still_denies(self, user, repo, agent, monkeypatch):
        """PROMPT_RELAY=0 outranks auto_mode: `ask()` 404s before auto_mode
        is ever consulted."""
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"auto_mode": True})
        issue = open_issue(user, repo, "auto mode vs the kill switch")
        run = send(user, repo, issue["card_number"], "implement", agent).json()["run"]
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET status='running', relay_token='tok' "
                        "WHERE id=?", (run["id"],))
        monkeypatch.setattr(config, "PROMPT_RELAY", False)
        res = user.post(f"/api/relay/{run['id']}/prompts",
                        json={"tool_name": "Bash", "input": {"command": "ls"}},
                        headers={"X-Gatekeep-Relay": "tok"})
        assert res.status_code == 404


class TestClassify:
    ALLOW = [
        ("Read", {"file_path": "x"}), ("Glob", {"pattern": "*.py"}),
        ("Grep", {"pattern": "x"}), ("NotebookRead", {"notebook_path": "x"}),
        ("TodoWrite", {"todos": []}),
        ("Bash", {"command": "ls -la"}),
        ("Bash", {"command": "cat file.txt"}),
        ("Bash", {"command": "git status"}),
        ("Bash", {"command": "git diff HEAD~1"}),
        ("Bash", {"command": "git log --oneline"}),
        ("Bash", {"command": "git show HEAD"}),
        ("Bash", {"command": "git rev-parse HEAD"}),
        ("Bash", {"command": "git ls-files"}),
        ("Bash", {"command": "git branch"}),
        ("Bash", {"command": "pytest -x tests/"}),
        ("Bash", {"command": "python -m pytest"}),
        ("Bash", {"command": "python3 -m pytest -k foo"}),
        ("Bash", {"command": "npm test"}),
        ("Bash", {"command": "npm run build"}),
        ("Bash", {"command": "node --version"}),
        ("Bash", {"command": "node -v"}),
        ("Bash", {"command": "find . -name '*.py'"}),
    ]

    ASK = [
        ("Write", {"file_path": "x", "content": "x"}),
        ("Edit", {"file_path": "x"}),
        ("NotebookEdit", {"notebook_path": "x"}),
        ("Task", {}),
        ("WebFetch", {"url": "http://x"}),
        ("WebSearch", {"query": "x"}),
        ("mcp__gatekeep__approve", {}),
        ("Bash", {}),                                 # no command
        ("Bash", {"command": ""}),
        ("Bash", {"command": "sudo ls"}),
        ("Bash", {"command": "curl http://example.com"}),
        ("Bash", {"command": "rm file.txt"}),
        ("Bash", {"command": "mv a b"}),
        ("Bash", {"command": "chmod +x a"}),
        ("Bash", {"command": "chown a b"}),
        ("Bash", {"command": "wget http://example.com"}),
        ("Bash", {"command": "ssh host"}),
        ("Bash", {"command": "nc -l 1234"}),
        ("Bash", {"command": "pip install x"}),
        ("Bash", {"command": "npm install x"}),
        ("Bash", {"command": "git push origin main"}),
        ("Bash", {"command": "git config user.name x"}),
        ("Bash", {"command": "git remote add x y"}),
        ("Bash", {"command": "git commit -m x"}),
        ("Bash", {"command": "git branch -D main"}),
        ("Bash", {"command": "gh pr list"}),
        ("Bash", {"command": "python script.py"}),
        ("Bash", {"command": "node app.js"}),
        ("Bash", {"command": "ls /etc/passwd"}),
        ("Bash", {"command": "cat ~/.ssh/id_rsa"}),
        ("Bash", {"command": "cat ../secret.txt"}),
        ("Bash", {"command": "find . -name '*.py' -exec rm {} +"}),
        # every blocking character, one command at a time
        ("Bash", {"command": "ls; rm -rf /"}),
        ("Bash", {"command": "ls && rm -rf /"}),
        ("Bash", {"command": "ls || true"}),
        ("Bash", {"command": "cat a.txt | grep x"}),
        ("Bash", {"command": "echo `whoami`"}),
        ("Bash", {"command": "echo $(whoami)"}),
        ("Bash", {"command": "ls > out.txt"}),
        ("Bash", {"command": "ls >> out.txt"}),
        ("Bash", {"command": "cat < in.txt"}),
        ("Bash", {"command": "ls\nrm -rf /"}),
        # not a dict
        ("Bash", "ls -la"),
        ("Bash", None),
    ]

    @pytest.mark.parametrize("tool_name,tool_input", ALLOW)
    def test_allow(self, tool_name, tool_input):
        assert autoapprove.classify(tool_name, tool_input) == "allow"

    @pytest.mark.parametrize("tool_name,tool_input", ASK)
    def test_ask(self, tool_name, tool_input):
        assert autoapprove.classify(tool_name, tool_input) == "ask"
