"""Deploy to tailnet.

Like the preview suite this runs a real server — ``python -m http.server``
against the deployment's own checkout — because what matters is a process
that boots, a port that gets re-pointed, an old copy that stops, and a checkout
that is removed. The one thing that is never real is `tailscale`: a stub at
`config.TAILSCALE_BIN` records every call and keeps a serve config in a file,
so a test can say exactly which entries were made and which were cleared.
"""
from __future__ import annotations

import http.client
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import PIN_HEADER
from gatekeep import config, deploy, preview, tailnet
from gatekeep.db import cursor

SERVE = f"{sys.executable} -m http.server $PORT --bind 127.0.0.1"
SERVE_WIDE = f"{sys.executable} -m http.server $PORT --bind 0.0.0.0"
NODE = "testbox.tail0000.ts.net"

STUB = f'''#!{sys.executable}
import json, sys
from pathlib import Path
here = Path(__file__).parent
args = sys.argv[1:]
with (here / "calls.log").open("a") as fh:
    fh.write(" ".join(args) + "\\n")
if args[:2] == ["status", "--json"]:
    print(json.dumps({{"BackendState": "Running",
                      "Self": {{"DNSName": "{NODE}.", "TailscaleIPs": ["127.0.0.2"]}}}}))
    sys.exit(0)
if args and args[0] == "serve":
    if (here / "deny").exists():
        sys.stderr.write("Access denied: serve config denied; must be root or the Tailscale operator\\n")
        sys.exit(1)
    state = here / "state.json"
    cfg = json.loads(state.read_text()) if state.exists() else {{"TCP": {{}}, "Web": {{}}}}
    if args[1:3] == ["status", "--json"]:
        print(json.dumps(cfg)); sys.exit(0)
    rest = [a for a in args[1:] if a != "--bg"]
    https = next((a.split("=", 1)[1] for a in rest if a.startswith("--https=")), "443")
    key = "{NODE}:" + https
    if rest[-1] == "off":
        cfg["Web"].pop(key, None); cfg["TCP"].pop(https, None)
    else:
        cfg["TCP"][https] = {{"HTTPS": True}}
        cfg["Web"][key] = {{"Handlers": {{"/": {{"Proxy": rest[-1]}}}}}}
    state.write_text(json.dumps(cfg)); sys.exit(0)
sys.exit(2)
'''


class FakeTailscale:
    def __init__(self, root: Path):
        self.root = root

    def calls(self) -> list[str]:
        path = self.root / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    def serve_calls(self) -> list[str]:
        return [c for c in self.calls() if c.startswith("serve --") or c.startswith("serve -")]

    def targets(self) -> dict[int, str]:
        return tailnet.serve_targets()

    def deny(self, on: bool) -> None:
        marker = self.root / "deny"
        if on:
            marker.write_text("")
        elif marker.exists():
            marker.unlink()
        tailnet.forget()


@pytest.fixture()
def fake_tailscale(tmp_path, monkeypatch):
    script = tmp_path / "tailscale"
    script.write_text(STUB)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(config, "TAILSCALE_BIN", str(script))
    tailnet.forget()
    yield FakeTailscale(tmp_path)
    tailnet.forget()


@pytest.fixture(autouse=True)
def quick_boot(monkeypatch):
    monkeypatch.setattr(config, "DEPLOY_BOOT_SECONDS", 15)
    monkeypatch.setattr(config, "DEPLOY_SETUP_SECONDS", 30)
    # The deployer thread would race the sweeps these tests drive by hand.
    monkeypatch.setattr(deploy, "poke", lambda: None)


@pytest.fixture(autouse=True)
def nothing_left_running():
    yield
    with cursor() as conn:
        rows = conn.execute("SELECT repo_id FROM deployments WHERE enabled=1").fetchall()
        for row in rows:
            repo = conn.execute(
                """SELECT r.*, u.username AS owner_name FROM repos r
                   JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
                (row["repo_id"],)).fetchone()
            if repo is not None:
                deploy.disable(conn, repo, deploy.system_actor(repo["owner_id"]), "test over")


@pytest.fixture()
def deploy_on(user, pin, fake_tailscale):
    res = user.put("/api/server/deploy", json={"enabled": True}, headers=pin)
    assert res.status_code == 200, res.text
    yield
    user.put("/api/server/deploy", json={"enabled": False}, headers=pin)


@pytest.fixture()
def deployable(user, repo):
    res = user.put(f"/api/repos/{repo['owner']}/{repo['name']}/preview-cmd",
                   json={"preview_cmd": SERVE})
    assert res.status_code == 200, res.text
    return repo


def base(repo) -> str:
    return f"/api/repos/{repo['owner']}/{repo['name']}"


def flip(client, repo, on: bool, headers=None):
    return client.put(f"{base(repo)}/deploy", json={"enabled": on}, headers=headers or {})


def row_of(repo):
    with cursor() as conn:
        return deploy.get(conn, repo["id"])


def wait_status(repo, wanted: str, timeout: float = 30):
    """Drive the deployer by hand until the row reads `wanted`."""
    deadline = time.time() + timeout
    row = row_of(repo)
    while time.time() < deadline:
        deploy.sweep()
        row = row_of(repo)
        if row is not None and row["status"] == wanted:
            return row
        time.sleep(0.2)
    return row


def fetch(port: int, path: str = "/") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    res = conn.getresponse()
    return res.status, res.read().decode("utf-8", "replace")


def move_default_branch(repo, filename: str = "NEW.txt", content: str = "moved\n") -> str:
    """Commit straight to the bare repository's default branch, as a push would."""
    from gatekeep import gitcmd
    git_dir = gitcmd.repo_path(repo["owner"], repo["name"])
    blob = gitcmd.run(git_dir, "hash-object", "-w", "--stdin", stdin=content.encode()).strip()
    branch = repo["default_branch"]
    tree_lines = gitcmd.run(git_dir, "ls-tree", branch).rstrip("\n")
    entry = f"100644 blob {blob}\t{filename}"
    tree = gitcmd.run(git_dir, "mktree",
                      stdin=(tree_lines + "\n" + entry + "\n").encode()).strip()
    parent = gitcmd.resolve(git_dir, branch)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x"}
    sha = gitcmd.run(git_dir, "commit-tree", tree, "-p", parent, "-m", f"add {filename}",
                     env=env).strip()
    gitcmd.run(git_dir, "update-ref", f"refs/heads/{branch}", sha)
    return sha


def audit_of(user, action):
    return [e for e in user.get("/api/audit").json()["events"] if e["action"] == action]


# --------------------------------------------------------------------------- #
# authority
# --------------------------------------------------------------------------- #

class TestAuthority:
    def test_no_scope_reaches_the_switch(self, user, deployable, agent_token, as_agent,
                                         deploy_on):
        from gatekeep.auth import ALL_SCOPES
        assert not any(s.startswith("deploy") for s in ALL_SCOPES)
        headers = as_agent(agent_token(list(ALL_SCOPES)))
        assert flip(user, deployable, True, headers).status_code == 403
        assert user.get(f"{base(deployable)}/deploy", headers=headers).status_code == 200

    def test_a_stranger_gets_the_repo_answer(self, user, second_user, deployable, deploy_on):
        assert flip(second_user, deployable, True).status_code == 403
        res = user.patch(base(deployable), json={"is_private": True})
        assert res.status_code == 200, res.text
        assert flip(second_user, deployable, True).status_code == 404
        assert second_user.get(f"{base(deployable)}/deploy").status_code == 404

    def test_on_needs_the_pin_and_off_does_not(self, user, pin, deployable, deploy_on):
        res = flip(user, deployable, True)
        assert res.status_code == 428, res.text
        assert res.json()["detail"]["pin"] == "required"
        res = flip(user, deployable, True, {"X-Gatekeep-Pin": "000000"})
        assert res.status_code == 403
        assert res.json()["detail"]["pin"] == "wrong"
        res = flip(user, deployable, True, pin)
        assert res.status_code == 200, res.text
        assert res.json()["enabled"] is True
        assert flip(user, deployable, False).status_code == 200
        assert audit_of(user, "repo.deploy")[0]["detail"] == "off"

    def test_the_instance_switch_is_admin_plus_pin(self, user, second_user, pin, fake_tailscale):
        assert second_user.get("/api/server/deploy").status_code == 403
        assert second_user.put("/api/server/deploy", json={"enabled": True}).status_code == 403
        assert user.put("/api/server/deploy", json={"enabled": True}).status_code == 428
        res = user.put("/api/server/deploy", json={"enabled": True}, headers=pin)
        assert res.status_code == 200, res.text
        assert res.json() == {**res.json(), "enabled": True, "source": "setting"}
        assert user.get("/api/me").json()["deploy"] is True
        assert audit_of(user, "server.deploy")[0]["detail"] == "on"
        user.put("/api/server/deploy", json={"enabled": False}, headers=pin)
        assert user.get("/api/me").json()["deploy"] is False


class TestRefusals:
    """Every refusal comes before the PIN is asked for."""

    def test_instance_off(self, user, deployable, fake_tailscale):
        res = flip(user, deployable, True)
        assert res.status_code == 409
        assert "off on this instance" in res.json()["detail"]
        assert user.get(base(deployable)).json()["deploy"]["reason"]

    def test_no_start_command(self, user, repo, deploy_on):
        res = flip(user, repo, True)
        assert res.status_code == 409
        assert "start command" in res.json()["detail"]

    def test_operator_not_set(self, user, deployable, deploy_on, fake_tailscale):
        fake_tailscale.deny(True)
        res = flip(user, deployable, True)
        assert res.status_code == 409, res.text
        assert "sudo tailscale set --operator=" in res.json()["detail"]
        state = user.get("/api/server/deploy").json()
        assert state["tailnet"]["ok"] is False
        assert "operator" in state["tailnet"]["error"]

    def test_the_cap(self, user, deployable, deploy_on, monkeypatch, pin):
        monkeypatch.setattr(config, "DEPLOY_MAX", 0)
        res = flip(user, deployable, True, pin)
        assert res.status_code == 409
        assert "cap" in res.json()["detail"]


# --------------------------------------------------------------------------- #
# the round trip
# --------------------------------------------------------------------------- #

class TestRoundTrip:
    def test_on_starts_serves_and_is_reachable(self, user, second_user, pin, deployable,
                                               deploy_on, fake_tailscale):
        res = flip(user, deployable, True, pin)
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "starting"
        assert res.json()["url"] is None
        assert res.json()["address"] == f"https://{NODE}:{config.DEPLOY_TSPORT_MIN}"

        row = wait_status(deployable, "running")
        assert row["status"] == "running", row["detail"]
        assert row["sha"]
        assert config.DEPLOY_PORT_MIN <= row["port"] <= config.DEPLOY_PORT_MAX
        serve = fake_tailscale.serve_calls()
        assert serve == [f"serve --bg --https={config.DEPLOY_TSPORT_MIN} http://127.0.0.1:{row['port']}"]
        assert fake_tailscale.targets() == {config.DEPLOY_TSPORT_MIN: f"http://127.0.0.1:{row['port']}"}

        status, body = fetch(row["port"])
        assert status == 200 and "README.md" in body

        mine = user.get(base(deployable)).json()["deploy"]
        assert mine["url"] == f"https://{NODE}:{config.DEPLOY_TSPORT_MIN}"
        theirs = second_user.get(base(deployable)).json()["deploy"]
        assert theirs["url"] == mine["url"]
        assert "detail" not in theirs and "reason" not in theirs
        started = audit_of(user, "deploy.start")
        assert started and started[0]["actor_kind"] == "system"

        # The log is the owner's.
        assert user.get(f"{base(deployable)}/deploy/log").status_code == 200
        assert second_user.get(f"{base(deployable)}/deploy/log").status_code == 403

    def test_a_stranger_never_sees_a_private_deployment(self, user, second_user, pin, deployable,
                                                        deploy_on):
        user.patch(base(deployable), json={"is_private": True})
        assert flip(user, deployable, True, pin).status_code == 200
        assert second_user.get(f"{base(deployable)}/deploy").status_code == 404
        assert second_user.get(base(deployable)).status_code == 404

    def test_a_second_sweep_changes_nothing(self, user, pin, deployable, deploy_on, fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "running")
        before = fake_tailscale.serve_calls()
        assert deploy.sweep() == 0
        after = row_of(deployable)
        assert after["pid"] == row["pid"] and after["generation"] == row["generation"]
        assert fake_tailscale.serve_calls() == before


# --------------------------------------------------------------------------- #
# the branch moves
# --------------------------------------------------------------------------- #

class TestRedeploy:
    def test_a_push_to_the_default_branch_redeploys(self, user, pin, deployable, deploy_on,
                                                    fake_tailscale):
        from gatekeep import gitcmd
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        old_pid, old_port, old_tree = first["pid"], first["port"], Path(first["worktree"])
        assert old_tree.is_dir()

        new_sha = move_default_branch(deployable)
        assert deploy.sweep() == 1
        second = row_of(deployable)
        assert second["status"] == "running", second["detail"]
        assert second["sha"] == new_sha and second["port"] != old_port
        assert second["generation"] == first["generation"] + 1
        # Re-pointed, never a second entry.
        assert fake_tailscale.targets() == {first["tsport"]: f"http://127.0.0.1:{second['port']}"}
        assert len(fake_tailscale.serve_calls()) == 2
        assert fetch(second["port"], "/NEW.txt") == (200, "moved\n")
        # The old copy is gone with its checkout.
        assert not preview.we_started(first)
        assert not old_tree.exists()
        assert Path(second["worktree"]).is_dir()
        assert audit_of(user, "deploy.redeploy")
        # And the branch itself was only ever read.
        git_dir = gitcmd.repo_path(deployable["owner"], deployable["name"])
        assert gitcmd.resolve(git_dir, deployable["default_branch"]) == new_sha
        assert old_pid != second["pid"]

    def test_after_push_pokes_only_for_the_default_branch(self, user, pin, deployable, deploy_on,
                                                          monkeypatch):
        pokes = []
        monkeypatch.setattr(deploy, "poke", lambda: pokes.append(1))
        with cursor() as conn:
            repo = conn.execute(
                """SELECT r.*, u.username AS owner_name FROM repos r
                   JOIN users u ON u.id = r.owner_id WHERE r.id=?""",
                (deployable["id"],)).fetchone()
            deploy.after_push(conn, repo, ["refs/heads/main"])
            assert pokes == []                       # not enabled yet
        assert flip(user, deployable, True, pin).status_code == 200
        pokes.clear()                                # turning on pokes too
        with cursor() as conn:
            deploy.after_push(conn, repo, ["refs/heads/feature"])
            assert pokes == []
            deploy.after_push(conn, repo, ["refs/heads/main"])
            assert pokes == [1]

    def test_a_push_that_does_not_boot_keeps_the_old_copy(self, user, pin, deployable, deploy_on,
                                                          fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        assert user.put(f"{base(deployable)}/preview-cmd",
                        json={"preview_cmd": "exit 3"}).status_code == 200
        new_sha = move_default_branch(deployable)
        serve_before = len(fake_tailscale.serve_calls())
        for attempt in range(1, config.DEPLOY_RESTARTS + 1):
            deploy.sweep()
            row = row_of(deployable)
            assert row["status"] == "running"
            assert row["sha"] == first["sha"]
            assert row["failed_sha"] == new_sha and row["attempts"] == attempt
            assert "still serving" in row["detail"] and "exit" in row["detail"]
        # Struck out: no more attempts until the branch moves.
        assert deploy.sweep() == 0
        assert row_of(deployable)["attempts"] == config.DEPLOY_RESTARTS
        assert len(fake_tailscale.serve_calls()) == serve_before
        assert preview.we_started(first)
        assert fetch(first["port"])[0] == 200
        assert audit_of(user, "deploy.failed")
        # A fixed push clears it.
        user.put(f"{base(deployable)}/preview-cmd", json={"preview_cmd": SERVE})
        fixed = move_default_branch(deployable, "FIX.txt")
        assert deploy.sweep() == 1
        row = row_of(deployable)
        assert row["sha"] == fixed and row["attempts"] == 0 and row["detail"] == ""

    def test_redeploy_now_restarts_at_the_same_head(self, user, pin, deployable, deploy_on):
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        res = user.post(f"{base(deployable)}/deploy/redeploy")
        assert res.status_code == 200, res.text
        assert deploy.sweep() == 1
        second = row_of(deployable)
        assert second["sha"] == first["sha"] and second["pid"] != first["pid"]
        assert not preview.we_started(first)


# --------------------------------------------------------------------------- #
# off, and what a reboot leaves
# --------------------------------------------------------------------------- #

class TestOffAndBack:
    def test_off_stops_clears_and_removes(self, user, pin, deployable, deploy_on, fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "running")
        res = flip(user, deployable, False)
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "off" and res.json()["url"] is None
        assert not preview.we_started(row)
        assert not Path(row["worktree"]).exists()
        assert fake_tailscale.serve_calls()[-1] == f"serve --https={row['tsport']} off"
        assert fake_tailscale.targets() == {}
        assert audit_of(user, "deploy.stop")
        # The HTTPS port is free for the next one.
        assert flip(user, deployable, True, pin).json()["tsport"] == row["tsport"]

    def test_a_dead_process_is_restarted(self, user, pin, deployable, deploy_on, fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        os.killpg(first["pid"], signal.SIGKILL)
        deadline = time.time() + 5
        while preview.we_started(first) and time.time() < deadline:
            time.sleep(0.1)
        assert deploy.sweep() == 1
        second = row_of(deployable)
        assert second["status"] == "running" and second["pid"] != first["pid"]
        assert second["attempts"] == 1                 # a strike, cleared once it stays up
        assert fake_tailscale.targets() == {first["tsport"]: f"http://127.0.0.1:{second['port']}"}

    def test_a_crash_loop_ends_in_failed(self, user, pin, deployable, deploy_on):
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "running")
        for _ in range(config.DEPLOY_RESTARTS):
            os.killpg(row["pid"], signal.SIGKILL)
            deadline = time.time() + 5
            while preview.we_started(row) and time.time() < deadline:
                time.sleep(0.1)
            deploy.sweep()
            row = row_of(deployable)
        assert row["status"] == "failed"
        assert "waiting for a push" in row["detail"]
        assert deploy.sweep() == 0

    def test_a_reboot_brings_it_back(self, user, pin, deployable, deploy_on, fake_tailscale):
        """After a reboot the pid is somebody else's or nobody's, and the serve
        entry may be gone with it. The first sweep rebuilds both."""
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        os.killpg(first["pid"], signal.SIGKILL)
        deadline = time.time() + 5
        while preview.we_started(first) and time.time() < deadline:
            time.sleep(0.1)
        (fake_tailscale.root / "state.json").unlink()
        with cursor() as conn:
            conn.execute("UPDATE deployments SET start_time=1 WHERE id=?", (first["id"],))
        deploy._children.clear()
        assert deploy.sweep() == 1
        second = row_of(deployable)
        assert second["status"] == "running"
        assert fake_tailscale.targets() == {first["tsport"]: f"http://127.0.0.1:{second['port']}"}

    def test_a_live_process_is_adopted_not_restarted(self, user, pin, deployable, deploy_on,
                                                     fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        first = wait_status(deployable, "running")
        deploy._children.clear()                       # what a restart forgets
        (fake_tailscale.root / "state.json").unlink()  # and a serve entry gone missing
        assert deploy.sweep() == 0
        second = row_of(deployable)
        assert second["pid"] == first["pid"]
        assert fake_tailscale.targets() == {first["tsport"]: f"http://127.0.0.1:{first['port']}"}

    def test_deleting_the_repo_tears_it_down(self, user, pin, deployable, deploy_on, fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "running")
        assert user.delete(base(deployable), headers=pin).status_code == 200
        assert not preview.we_started(row)
        assert fake_tailscale.targets() == {}
        assert not Path(row["worktree"]).exists()

    def test_the_instance_switch_off_starts_nothing(self, user, pin, deployable, deploy_on):
        assert flip(user, deployable, True, pin).status_code == 200
        user.put("/api/server/deploy", json={"enabled": False}, headers=pin)
        assert deploy.sweep() == 0
        assert row_of(deployable)["status"] == "starting"


# --------------------------------------------------------------------------- #
# what runs, and how
# --------------------------------------------------------------------------- #

class TestTheCommand:
    def test_setup_runs_first_in_the_checkout_without_api_keys(self, user, pin, deployable,
                                                                deploy_on, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
        res = user.put(f"{base(deployable)}/setup-cmd",
                       json={"setup_cmd": "echo hi > SETUP.txt && env > ENV.txt"})
        assert res.status_code == 200, res.text
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "running")
        assert fetch(row["port"], "/SETUP.txt") == (200, "hi\n")
        status, env = fetch(row["port"], "/ENV.txt")
        assert status == 200
        assert "ANTHROPIC_API_KEY" not in env
        assert f"PORT={row['port']}" in env and "HOST=127.0.0.1" in env
        assert "GATEKEEP_DEPLOY=1" in env
        assert f"GATEKEEP_DEPLOY_URL={row['url']}" in env

    def test_a_failing_setup_never_starts_the_app(self, user, pin, deployable, deploy_on,
                                                  fake_tailscale):
        user.put(f"{base(deployable)}/setup-cmd", json={"setup_cmd": "exit 7"})
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "failed")
        assert row["status"] == "failed"
        assert "setup command failed" in row["detail"] and "7" in row["detail"]
        assert fake_tailscale.serve_calls() == []
        assert not list(config.DEPLOY_DIR.glob(f"deploy-{row['id']}-*/"))

    def test_an_app_that_binds_every_interface_is_stopped(self, user, pin, deployable, deploy_on,
                                                          fake_tailscale):
        user.put(f"{base(deployable)}/preview-cmd", json={"preview_cmd": SERVE_WIDE})
        assert flip(user, deployable, True, pin).status_code == 200
        row = wait_status(deployable, "failed")
        assert row["status"] == "failed", row["detail"]
        assert "127.0.0.2" in row["detail"] and "$HOST" in row["detail"]
        assert fake_tailscale.serve_calls() == []

    def test_a_refused_serve_fails_the_deploy_with_the_fix(self, user, pin, deployable, deploy_on,
                                                           fake_tailscale):
        assert flip(user, deployable, True, pin).status_code == 200
        fake_tailscale.deny(True)
        row = wait_status(deployable, "failed")
        assert "sudo tailscale set --operator=" in row["detail"]

    def test_the_deploy_dir_guard(self, tmp_path):
        assert not deploy._under_deploy_dir(tmp_path)
        assert not deploy._under_deploy_dir(config.DEPLOY_DIR)
        assert deploy._under_deploy_dir(config.DEPLOY_DIR / "deploy-1-1")


# --------------------------------------------------------------------------- #
# the tailscale seam
# --------------------------------------------------------------------------- #

class TestTailnet:
    def test_a_missing_binary_is_a_sentence(self, monkeypatch):
        monkeypatch.setattr(config, "TAILSCALE_BIN", "/nonexistent/tailscale")
        tailnet.forget()
        assert "not installed" in (tailnet.preflight() or "")

    def test_a_refusal_names_the_operator_command(self, fake_tailscale):
        fake_tailscale.deny(True)
        with pytest.raises(tailnet.TailnetError) as exc:
            tailnet.serve_set(8443, 8950)
        assert "sudo tailscale set --operator=" in str(exc.value)
        assert "operator" in (tailnet.preflight(fresh=True) or "")

    def test_orphan_entries_in_range_are_cleared(self, user, deploy_on, fake_tailscale):
        """A `--bg` entry from a previous install, pointing into gatekeep's own
        port range, is removed; anything else is left alone."""
        tailnet.serve_set(config.DEPLOY_TSPORT_MIN, config.DEPLOY_PORT_MIN)
        tailnet.serve_set(443, 8811)
        tailnet.serve_set(config.DEPLOY_TSPORT_MIN + 1, 3000)
        deploy.sweep()
        assert set(fake_tailscale.targets()) == {443, config.DEPLOY_TSPORT_MIN + 1}


def make(client, headers=None, **extra):
    import uuid
    body = {"name": f"d{uuid.uuid4().hex[:8]}", "description": "a tool",
            "template": True, "deploy": True, **extra}
    return client.post("/api/repos", json=body, headers=headers or {})


class TestDeployAtCreate:
    """A repository is put on the tailnet as it is made: the same switch and
    the same PIN as the head's, asked for before anything exists, and every
    refusal a sentence on the new repository rather than a failed creation."""

    def test_a_new_repository_is_deployed_as_it_is_made(self, user, pin, deploy_on,
                                                        fake_tailscale):
        res = make(user, pin)
        assert res.status_code == 201, res.text
        made = res.json()
        assert made["note"] == ""
        assert made["deploy"]["enabled"] is True
        assert made["deploy"]["status"] == "starting"

        row = wait_status(made, "running")
        assert row["status"] == "running", row["detail"]
        status, body = fetch(row["port"])
        assert status == 200 and "<html" in body.lower()
        assert fake_tailscale.targets() == {config.DEPLOY_TSPORT_MIN: f"http://127.0.0.1:{row['port']}"}
        assert user.get(base(made)).json()["deploy"]["url"] == \
            f"https://{NODE}:{config.DEPLOY_TSPORT_MIN}"
        assert audit_of(user, "repo.deploy")

    def test_without_the_pin_nothing_is_made(self, user, pin, deploy_on):
        before = {r["name"] for r in user.get("/api/repos?scope=mine").json()["repos"]}
        res = make(user)
        assert res.status_code == 428, res.text
        assert res.json()["detail"]["pin"] == "required"
        after = {r["name"] for r in user.get("/api/repos?scope=mine").json()["repos"]}
        assert after == before
        with cursor() as conn:
            assert conn.execute("SELECT COUNT(*) FROM deployments WHERE enabled=1"
                                ).fetchone()[0] == 0

    def test_a_wrong_pin_makes_nothing(self, user, pin, deploy_on):
        res = make(user, {"X-Gatekeep-Pin": "000000"}, name="wrongpin")
        assert res.status_code == 403, res.text
        assert not list(Path(config.REPOS_DIR).glob("*/wrongpin.git"))
        assert user.get("/api/repos/tester/wrongpin").status_code == 404

    def test_a_refusal_creates_it_without_asking(self, user, pin, fake_tailscale):
        """Deployments off on the instance: no PIN is asked for, the repository
        is made, and the note says what to do."""
        res = make(user)
        assert res.status_code == 201, res.text
        made = res.json()
        assert "deployments are off" in made["note"]
        assert made["deploy"]["enabled"] is False
        with cursor() as conn:
            assert deploy.get(conn, made["id"]) is None

    def test_a_planned_repository_waits_for_its_plan(self, user, pin, deploy_on):
        res = make(user, initialize=False)
        assert res.status_code == 201, res.text
        made = res.json()
        assert "plan" in made["note"]
        assert made["is_app"] is True and made["empty"] is True
        with cursor() as conn:
            assert deploy.get(conn, made["id"]) is None

    def test_the_cap_is_a_note_too(self, user, pin, deploy_on, monkeypatch):
        monkeypatch.setattr(config, "DEPLOY_MAX", 0)
        res = make(user)
        assert res.status_code == 201, res.text
        assert "the cap is 0" in res.json()["note"]
