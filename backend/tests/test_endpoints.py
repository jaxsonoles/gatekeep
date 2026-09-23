"""The endpoint check: the last hop before a pull opens, on a repository
with a start command.

The app is real (a Python server started by the repository's own start
command, on loopback), the relay is real, and the CLI is a script that
speaks MCP to it and calls `fetch`. What is never real is the model.
"""
from __future__ import annotations

import json
import stat
import sys

import pytest

from gatekeep import checks, config, pipeline, relay, worker
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor

from test_evidence import _rows, _verify
from test_pipeline import (_cli, card_column, card_of, comments_on, drain, new_agent,
                           open_issue, pulls_of, send, set_pipeline)


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


# The app under test: one page saying whether a secret reached it, and one
# route that raises. Written by the coder so it is the branch's own.
APP = r'''
import http.server, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/boom":
            self.send_response(500); self.end_headers(); self.wfile.write(b"boom"); return
        body = ("secret=" + os.environ.get("APP_SECRET", "unset")
                + " data=" + os.environ.get("APP_DATA_DIR", "none")).encode()
        self.send_response(200); self.send_header("Content-Type", "text/plain")
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer((os.environ["HOST"], int(os.environ["PORT"])), H).serve_forever()
'''

# A CLI that finds the fetch tool, calls the app, and writes what it saw into
# its verdict line's surroundings. The verdict is whatever the test asked for.
PROBING_CLI = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
cfg = json.load(open(args[args.index("--mcp-config") + 1]))
server = cfg["mcpServers"]["gatekeep"]
env = dict(os.environ); env.update(server["env"])
proc = subprocess.Popen([server["command"], *server["args"]], env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def call(method, params=None, msg_id=1):
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method,
                                 "params": params or {}}) + "\n"); proc.stdin.flush()
    return json.loads(proc.stdout.readline())
call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "fake-claude", "version": "0"}})
tools = [t["name"] for t in call("tools/list", msg_id=2)["result"]["tools"]]
if "fetch" not in tools:
    print(json.dumps({"type": "result", "result": "no fetch tool: " + ",".join(tools)}))
    sys.exit(0)
def fetch(method, path, msg_id):
    r = call("tools/call", {"name": "fetch", "arguments": {"method": method, "path": path}},
             msg_id=msg_id)
    return json.loads(r["result"]["content"][0]["text"])
root = fetch("GET", "/", 3)
boom = fetch("GET", "/boom", 4)
away = fetch("GET", "http://example.com/", 5)
verdict = os.environ.get("PROBE_VERDICT", "pass")
report = ("## Endpoints\n\n| GET | / | %s | %s |\n| GET | /boom | %s | |\n| away | %s |\n\n"
          "## Findings\n\nNone.\n\nVerdict: %s") % (
    root.get("status"), root.get("body", "")[:80], boom.get("status"),
    away.get("error", "allowed?!"), verdict)
print(json.dumps({"type": "result", "result": report}))
proc.stdin.close(); proc.wait(timeout=10)
'''


def _coder_writes_app(tmp_path, monkeypatch):
    script = tmp_path / "coder"
    script.write_text(
        "#!/usr/bin/env bash\nmkdir -p app\ncat > app/__main__.py <<'PY'\n" + APP + "PY\n"
        "echo '{\"type\":\"result\",\"result\":\"Wrote the app.\",\"total_cost_usd\":0.2}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "AGENT_CLI", str(script))
    return script


@pytest.fixture()
def probing_cli(tmp_path, monkeypatch):
    def make(verdict: str = "pass"):
        script = tmp_path / f"probe-{verdict}"
        script.write_text(PROBING_CLI)
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("PROBE_VERDICT", verdict)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))
        return script
    return make


def _set_preview(user, repo, command):
    res = user.put(f"/api/repos/{repo['full_name']}/preview-cmd",
                   json={"preview_cmd": command})
    assert res.status_code == 200, res.text


def _checker(user):
    """An agent on the shipped Endpoint checker role."""
    with cursor() as conn:
        role = conn.execute(
            "SELECT id FROM agent_roles WHERE slug='endpoints' ORDER BY id LIMIT 1").fetchone()
    import uuid
    res = user.post("/api/agents", json={"name": f"chk{uuid.uuid4().hex[:8]}",
                                         "role_id": role["id"]})
    assert res.status_code == 201, res.text
    return res.json()


class TestTheRelayFetch:
    def test_refuses_any_host(self):
        for bad in ("http://example.com/", "//evil/x", "example.com/x", "/x\r\nHost: y"):
            assert "error" in relay.fetch("1", "GET", bad)
        assert "error" in relay.fetch("1", "TRACE", "/")
        assert "error" in relay.fetch("", "GET", "/")

    def test_reaches_a_loopback_port(self, tmp_path):
        import http.server, socket, threading
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
        srv = http.server.HTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            got = relay.fetch(str(port), "GET", "/nope")
            assert got["status"] == 404 and "body" in got
        finally:
            srv.shutdown()

    def test_the_tool_is_listed_only_with_a_port(self):
        with_port = json.loads(worker.relay_config(1, "t", 8123))
        without = json.loads(worker.relay_config(1, "t"))
        assert with_port["mcpServers"]["gatekeep"]["env"]["GATEKEEP_RELAY_PORT"] == "8123"
        assert "GATEKEEP_RELAY_PORT" not in without["mcpServers"]["gatekeep"]["env"]


class TestTheVerdict:
    @pytest.mark.parametrize("text, expected", [
        ("## Endpoints\n\nall good\n\nVerdict: pass", "pass"),
        ("Verdict: passed\n\nfine", "pass"),
        ("Verdict: fail", "fail"),
        ("## Endpoints\n\nlooks fine to me", "fail"),
        ("Verdict: pass, once /x is fixed", "fail"),
        ("", "fail"),
    ])
    def test_absent_or_hedged_is_fail(self, text, expected):
        assert pipeline.endpoint_verdict(text) == expected


class TestTheHop:
    def _land(self, user, repo, agent, tmp_path, monkeypatch, *, reviewer=None):
        """Implement lands the app; a reviewer approves, or none is set."""
        _set_preview(user, repo, f"{sys.executable} -m app")
        _verify(user, repo, "true")
        checker = _checker(user)
        slots = {"implement": agent["id"], "endpoints": checker["id"]}
        if reviewer is not None:
            slots["review"] = reviewer["id"]
        set_pipeline(user, repo, **slots)
        issue = open_issue(user, repo)
        _coder_writes_app(tmp_path, monkeypatch)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())          # implement lands
        if reviewer is not None:
            _cli(tmp_path, monkeypatch,
                 "echo '{\"type\":\"result\",\"result\":\"Verdict: approve\"}'\n", "approver")
            worker.execute(worker.claim_next())      # review approves
        return issue, checker

    def test_the_head_is_booted_with_no_secrets_and_probed(
            self, user, repo, agent, tmp_path, monkeypatch, probing_cli):
        res = user.put(f"/api/repos/{repo['full_name']}/env/APP_SECRET",
                       json={"value": "hunter2"})
        assert res.status_code == 200, res.text
        issue, checker = self._land(user, repo, agent, tmp_path, monkeypatch)
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "endpoints" and card["run_status"] == "queued"
        assert pulls_of(user, repo) == [], "no pull before the endpoint check"
        probing_cli("pass")
        run = worker.claim_next()
        assert run["agent_id"] == checker["id"]
        assert "fetch tool" in run["task"]
        worker.execute(run)
        detail = user.get(f"/api/runs/{run['id']}").json()
        assert detail["run"]["status"] == "succeeded", detail["run"]["summary"]
        summary = detail["run"]["summary"]
        assert "| GET | / | 200 | secret=unset" in summary, summary
        assert "| GET | /boom | 500 |" in summary
        assert "path must start with" in summary, "a host is refused"
        assert any("answers on port" in e["message"] for e in detail["events"])
        # It is a pull now, and a check row on the head.
        assert len(pulls_of(user, repo)) == 1
        assert card_column(user, repo, issue["card_number"]) == "review"
        rows = [r for r in _rows(repo["id"]) if r["kind"] == "endpoints"]
        assert len(rows) == 1 and rows[0]["status"] == "passed"
        assert rows[0]["head_sha"] == detail["run"]["head_sha"]
        pull = pulls_of(user, repo)[0]
        state = user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                         ).json()["check"]
        assert state["status"] == "passed", "the test batch is still the batch"
        assert [c["name"] for c in state["checks"]] == ["verify"]
        assert state["endpoints"] == "passed"
        posted = comments_on(user, repo, issue["number"])
        assert any(c["body"].startswith("## Endpoints — passed") for c in posted)
        assert not list(config.WORK_DIR.glob("run-*.data")), "the scratch data is gone"

    def test_a_fail_sends_it_back_like_changes(
            self, user, repo, agent, tmp_path, monkeypatch, probing_cli):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy", json={"auto_loop": True})
        issue, _ = self._land(user, repo, agent, tmp_path, monkeypatch)
        probing_cli("fail")
        worker.execute(worker.claim_next())
        assert pulls_of(user, repo) == []
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "implement" and card["run_status"] == "queued"
        assert card["auto_runs"] == 1
        run = user.get(f"/api/runs/{card['run_id']}").json()["run"]
        assert "## Endpoints" in run["task"], "the report is the next pass's brief"
        rows = [r for r in _rows(repo["id"]) if r["kind"] == "endpoints"]
        assert rows[-1]["status"] == "failed"

    def test_no_verdict_is_fail_and_waits_with_the_loop_off(
            self, user, repo, agent, tmp_path, monkeypatch):
        issue, _ = self._land(user, repo, agent, tmp_path, monkeypatch)
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"result\":\"Looks fine.\"}'\n", "vague")
        worker.execute(worker.claim_next())
        assert pulls_of(user, repo) == []
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        assert worker.claim_next() is None
        posted = comments_on(user, repo, issue["number"])
        assert any(c["body"].startswith("## Endpoints — failed") for c in posted)

    def test_after_a_review_the_hop_runs_before_the_pull(
            self, user, repo, agent, tmp_path, monkeypatch, probing_cli):
        reviewer = new_agent(user)
        issue, checker = self._land(user, repo, agent, tmp_path, monkeypatch,
                                    reviewer=reviewer)
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "endpoints"
        assert pulls_of(user, repo) == []
        probing_cli("pass")
        worker.execute(worker.claim_next())
        pulls = pulls_of(user, repo)
        assert len(pulls) == 1
        body = user.get(f"/api/repos/{repo['full_name']}/pulls/{pulls[0]['number']}"
                        ).json()["pull"]["body"]
        assert "Verdict: approve" in body, "the review still rides on the pull"

    def test_a_passed_head_is_not_checked_again(
            self, user, repo, agent, tmp_path, monkeypatch, probing_cli):
        reviewer = new_agent(user)
        issue, _ = self._land(user, repo, agent, tmp_path, monkeypatch, reviewer=reviewer)
        probing_cli("pass")
        worker.execute(worker.claim_next())          # endpoints pass -> pull
        # Review again on the same tree: approve, and the pull is refreshed
        # without booting the app a second time.
        _cli(tmp_path, monkeypatch,
             "echo '{\"type\":\"result\",\"result\":\"Verdict: approve\"}'\n", "approver")
        send(user, repo, issue["card_number"], "review")
        worker.execute(worker.claim_next())
        card = card_of(user, repo, issue["card_number"])
        assert card["stage"] == "review" and card["pull_number"]
        assert worker.claim_next() is None
        rows = [r for r in _rows(repo["id"]) if r["kind"] == "endpoints"]
        assert len(rows) == 1

    def test_no_start_command_skips_the_hop(self, user, repo, agent, tmp_path, monkeypatch):
        _verify(user, repo, "true")
        checker = _checker(user)
        set_pipeline(user, repo, implement=agent["id"], endpoints=checker["id"])
        issue = open_issue(user, repo)
        _coder_writes_app(tmp_path, monkeypatch)
        send(user, repo, issue["card_number"], "implement")
        drain()
        assert len(pulls_of(user, repo)) == 1
        assert card_column(user, repo, issue["card_number"]) == "review"

    def test_an_app_that_does_not_start_is_a_failed_check(
            self, user, repo, agent, tmp_path, monkeypatch, probing_cli):
        _set_preview(user, repo, "echo cannot-boot; exit 3")
        _verify(user, repo, "true")
        checker = _checker(user)
        set_pipeline(user, repo, implement=agent["id"], endpoints=checker["id"])
        issue = open_issue(user, repo)
        _coder_writes_app(tmp_path, monkeypatch)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())
        probing_cli("pass")
        run = worker.claim_next()
        worker.execute(run)
        detail = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert detail["status"] == "failed" and detail["verify_status"] == "failed"
        assert "did not start" in detail["fail_reason"]
        rows = [r for r in _rows(repo["id"]) if r["kind"] == "endpoints"]
        assert rows[-1]["status"] == "failed" and "cannot-boot" in rows[-1]["output"]
        assert card_column(user, repo, issue["card_number"]) == "backlog"
        posted = comments_on(user, repo, issue["number"])
        assert any("could not start the app" in c["body"] for c in posted)

    def test_a_person_cannot_send_a_card_to_endpoints(self, user, repo, agent):
        issue = open_issue(user, repo)
        res = send(user, repo, issue["card_number"], "endpoints", agent)
        assert res.status_code == 400
        assert "endpoints" not in res.json()["detail"].split("one of")[-1]

    def test_the_role_ships_closed(self, client):
        with cursor() as conn:
            role = conn.execute(
                "SELECT * FROM agent_roles WHERE slug='endpoints' LIMIT 1").fetchone()
        assert role is not None
        assert role["write_scope"] == "none"
        assert "Bash" in role["disallowed_tools"]
        assert relay.FETCH_TOOL in role["allowed_tools"]

    def test_an_agent_cannot_name_the_checker(self, user, repo, agent, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                       json={"endpoints_agent_id": agent["id"]}, headers=as_agent(token))
        assert res.status_code == 403
