"""The PIN as the account's second factor, and the worker switch it guards.

A session is a cookie on a machine. What spends money or hands out authority
asks for the PIN as well: approving a run, minting a token, deleting a repo,
turning the worker on. One PIN, one guess count, one lock — the phone's
Approve and the web share all three — and a lock opens only to the password.
"""
import sqlite3
import time

import pytest

from conftest import PIN, PIN_HEADER, ensure_pin
from gatekeep import config, db, hostaccount, worker
from gatekeep.db import cursor


def _gated_run(user, repo, agent, agent_token, as_agent):
    token = agent_token(["repo:read", "runs:write"])
    res = user.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                       "task": "x"}, headers=as_agent(token))
    assert res.status_code == 201, res.text
    assert res.json()["status"] == "awaiting_approval"
    return res.json()


def _clear(user):
    res = user.post("/api/pin/clear", json={"current_pin": PIN})
    if res.status_code != 200:
        res = user.post("/api/pin/clear", json={"password": "hunter2"})
    assert res.status_code == 200, res.text


def _audit(user, action):
    return [e for e in user.get("/api/audit").json()["events"] if e["action"] == action]


# --------------------------------------------------------------------------- #
# setting, changing, clearing
# --------------------------------------------------------------------------- #

class TestSettingThePin:
    def test_the_first_pin_needs_only_the_session(self, user, pin):
        _clear(user)
        assert user.get("/api/me").json()["pin"] == {
            "set": False, "locked": False, "failures_left": config.PIN_MAX_FAILURES, "max": config.PIN_MAX_FAILURES}
        res = user.put("/api/pin", json={"pin": PIN})
        assert res.status_code == 200 and res.json()["set"] is True
        assert _audit(user, "pin.set")[0]["detail"] == "first"

    def test_a_pin_is_four_to_eight_digits(self, user, pin):
        for bad in ("abcd", "12 34", "123456789"):
            res = user.put("/api/pin", json={"pin": bad, "current_pin": PIN})
            assert res.status_code in (400, 422), bad
        assert user.put("/api/pin", json={"pin": "12345678", "current_pin": PIN}).status_code == 200
        ensure_pin(user)

    def test_changing_it_needs_the_current_pin_or_the_password(self, user, pin):
        """A page left open must not be enough to swap the factor."""
        assert user.put("/api/pin", json={"pin": "1357"}).status_code == 400
        assert user.put("/api/pin", json={"pin": "1357", "current_pin": "000000"}).status_code == 403
        assert user.get("/api/pin").json()["failures_left"] == config.PIN_MAX_FAILURES - 1
        assert user.put("/api/pin", json={"pin": "1357", "current_pin": PIN}).status_code == 200
        assert _audit(user, "pin.set")[0]["detail"] == "by pin"
        assert user.put("/api/pin", json={"pin": PIN, "password": "hunter2"}).status_code == 200
        assert _audit(user, "pin.set")[0]["detail"] == "by password"
        assert user.get("/api/pin").json()["failures_left"] == config.PIN_MAX_FAILURES

    def test_a_wrong_password_changes_nothing(self, user, pin):
        assert user.put("/api/pin", json={"pin": "1357", "password": "nope"}).status_code == 403
        # The old PIN still works, so nothing moved.
        assert user.put("/api/pin", json={"pin": PIN, "current_pin": PIN}).status_code == 200

    def test_guessing_the_password_here_is_throttled_like_the_login_form(
            self, user, pin, monkeypatch):
        monkeypatch.setattr(config, "LOGIN_MAX_FAILURES", 2)
        for _ in range(2):
            assert user.put("/api/pin", json={"pin": "1357", "password": "nope"}).status_code == 403
        assert user.put("/api/pin", json={"pin": "1357", "password": "hunter2"}).status_code == 429
        hostaccount.forget()

    def test_under_system_auth_the_password_is_the_server_accounts(
            self, user, pin, monkeypatch):
        """Never gatekeep's own hash: that account has none worth checking."""
        seen = []
        monkeypatch.setattr(config, "system_auth", lambda: True)
        monkeypatch.setattr(hostaccount, "lookup", lambda name: object() if name else None)
        monkeypatch.setattr(hostaccount, "verify",
                            lambda account, pw: seen.append(pw) or pw == "server-secret")
        with cursor() as conn:
            conn.execute("UPDATE users SET os_user='tester' WHERE username='tester'")
        try:
            assert user.put("/api/pin", json={"pin": "1357", "password": "hunter2"}).status_code == 403
            assert user.put("/api/pin", json={"pin": PIN, "password": "server-secret"}).status_code == 200
            assert seen == ["hunter2", "server-secret"]
        finally:
            with cursor() as conn:
                conn.execute("UPDATE users SET os_user=NULL WHERE username='tester'")

    def test_clearing_needs_proof_too(self, user, pin):
        assert user.post("/api/pin/clear", json={}).status_code == 400
        assert user.post("/api/pin/clear", json={"current_pin": "000000"}).status_code == 403
        res = user.post("/api/pin/clear", json={"current_pin": PIN})
        assert res.status_code == 200 and res.json()["set"] is False
        assert user.get("/api/me").json()["pin"]["set"] is False
        assert _audit(user, "pin.clear")[0]["detail"] == "by pin"
        assert user.post("/api/pin/clear", json={"current_pin": PIN}).status_code == 400

    def test_the_pin_never_comes_back_out(self, user, pin):
        for path in ("/api/pin", "/api/me", "/api/audit"):
            assert PIN not in user.get(path).text


# --------------------------------------------------------------------------- #
# the step-up on the web
# --------------------------------------------------------------------------- #

class TestTheStepUp:
    def test_no_pin_means_go_and_set_one(self, user, agent, pin):
        _clear(user)
        res = user.post(f"/api/agents/{agent['id']}/tokens", json={"scopes": ["repo:read"]})
        assert res.status_code == 428
        assert res.json()["detail"]["pin"] == "unset"
        assert user.get(f"/api/agents/{agent['id']}").json()["tokens"] == []

    def test_the_header_is_asked_for_then_checked(self, user, agent, pin):
        url = f"/api/agents/{agent['id']}/tokens"
        res = user.post(url, json={"scopes": ["repo:read"]})
        assert res.status_code == 428 and res.json()["detail"]["pin"] == "required"
        res = user.post(url, json={"scopes": ["repo:read"]}, headers={"X-Gatekeep-Pin": "000000"})
        assert res.status_code == 403
        assert res.json()["detail"] == {"message": f"wrong PIN — {config.PIN_MAX_FAILURES - 1} left",
                                        "pin": "wrong", "failures_left": config.PIN_MAX_FAILURES - 1}
        assert user.get(f"/api/agents/{agent['id']}").json()["tokens"] == []
        res = user.post(url, json={"scopes": ["repo:read"]}, headers=PIN_HEADER)
        assert res.status_code == 201
        assert user.get("/api/pin").json()["failures_left"] == config.PIN_MAX_FAILURES

    def test_wrong_guesses_lock_it_and_only_the_password_reopens(self, user, agent, pin):
        url = f"/api/agents/{agent['id']}/tokens"
        for _ in range(config.PIN_MAX_FAILURES - 1):
            assert user.post(url, json={"scopes": ["repo:read"]},
                             headers={"X-Gatekeep-Pin": "000000"}).status_code == 403
        res = user.post(url, json={"scopes": ["repo:read"]}, headers={"X-Gatekeep-Pin": "000000"})
        assert res.status_code == 423 and res.json()["detail"]["pin"] == "locked"
        assert _audit(user, "pin.locked")[0]["detail"] == "web"
        # The right PIN is no longer any use, on this or on a change.
        assert user.post(url, json={"scopes": ["repo:read"]}, headers=PIN_HEADER).status_code == 423
        assert user.get("/api/me").json()["pin"]["locked"] is True
        assert user.put("/api/pin", json={"pin": "1357", "current_pin": PIN}).status_code == 403
        res = user.put("/api/pin", json={"pin": PIN, "password": "hunter2"})
        assert res.status_code == 200 and res.json() == {
            "set": True, "locked": False, "failures_left": config.PIN_MAX_FAILURES, "max": config.PIN_MAX_FAILURES}
        assert user.post(url, json={"scopes": ["repo:read"]}, headers=PIN_HEADER).status_code == 201

    def test_a_wrong_guess_is_kept_even_though_the_request_failed(self, user, agent, pin):
        """The request's connection rolls back on an error. The guess count is
        the one thing a failed request must leave behind."""
        user.post(f"/api/agents/{agent['id']}/tokens", json={"scopes": ["repo:read"]},
                  headers={"X-Gatekeep-Pin": "000000"})
        assert user.get("/api/pin").json()["failures_left"] == config.PIN_MAX_FAILURES - 1
        ensure_pin(user)

    def test_approve_asks_deny_does_not(self, user, repo, agent, agent_token, as_agent):
        run = _gated_run(user, repo, agent, agent_token, as_agent)
        assert user.post(f"/api/runs/{run['id']}/approve").status_code == 428
        assert user.post(f"/api/runs/{run['id']}/deny").status_code == 200
        run = _gated_run(user, repo, agent, agent_token, as_agent)
        res = user.post(f"/api/runs/{run['id']}/approve", headers=PIN_HEADER)
        assert res.status_code == 200 and res.json()["status"] == "queued"

    def test_somebody_elses_run_is_still_a_404_not_a_prompt(
            self, user, second_user, repo, agent, agent_token, as_agent):
        run = _gated_run(user, repo, agent, agent_token, as_agent)
        assert second_user.post(f"/api/runs/{run['id']}/approve").status_code == 404
        assert user.post("/api/runs/999999/approve").status_code == 404

    def test_deleting_a_repo_asks_once_it_is_yours_to_delete(self, user, second_user, repo, pin):
        assert user.delete("/api/repos/local/no-such-repo").status_code == 404
        assert second_user.delete(f"/api/repos/{repo['full_name']}").status_code == 403
        res = user.delete(f"/api/repos/{repo['full_name']}")
        assert res.status_code == 428 and res.json()["detail"]["pin"] == "required"
        assert user.get(f"/api/repos/{repo['full_name']}").status_code == 200
        assert user.delete(f"/api/repos/{repo['full_name']}", headers=PIN_HEADER).status_code == 200
        assert user.get(f"/api/repos/{repo['full_name']}").status_code == 404


# --------------------------------------------------------------------------- #
# the worker switch
# --------------------------------------------------------------------------- #

@pytest.fixture()
def switch_reset():
    """The setting outlives one test and wins over the environment once set,
    so put the database back to 'never touched' around each test."""
    def reset():
        with cursor() as conn:
            conn.execute("DELETE FROM server_settings WHERE key=?", (worker.SETTING_ENABLED,))
    reset()
    yield
    reset()


class TestTheWorkerSwitch:
    def test_it_is_the_admins_and_asks_for_the_pin(self, user, second_user, pin, switch_reset):
        assert second_user.get("/api/server/worker").status_code == 403
        assert second_user.put("/api/server/worker", json={"enabled": True}).status_code == 403
        assert user.put("/api/server/worker", json={"enabled": True}).status_code == 428
        state = user.get("/api/server/worker").json()
        assert state["enabled"] is False and state["source"] == "env"
        assert user.get("/api/me").json()["worker"] is False

    def test_turning_it_on_takes_effect_without_a_restart(self, user, pin, switch_reset):
        res = user.put("/api/server/worker", json={"enabled": True}, headers=PIN_HEADER)
        assert res.status_code == 200
        assert res.json()["enabled"] is True and res.json()["source"] == "setting"
        assert worker.enabled() is True
        assert user.get("/api/me").json()["worker"] is True
        assert _audit(user, "server.worker")[0]["detail"] == "on"
        res = user.put("/api/server/worker", json={"enabled": False}, headers=PIN_HEADER)
        assert res.json()["enabled"] is False and worker.enabled() is False
        assert _audit(user, "server.worker")[0]["detail"] == "off"

    def test_the_environment_is_only_the_default(self, user, pin, switch_reset, monkeypatch):
        monkeypatch.setattr(config, "WORKER_ENABLED", True)
        assert worker.enabled() is True
        assert user.get("/api/server/worker").json()["source"] == "env"
        user.put("/api/server/worker", json={"enabled": False}, headers=PIN_HEADER)
        assert worker.enabled() is False, "an admin's off beats the environment's on"

    def test_the_loop_claims_nothing_while_off(self, user, pin, switch_reset, monkeypatch):
        claims = []
        monkeypatch.setattr(worker, "claim_next", lambda: claims.append(time.time()))
        monkeypatch.setattr(worker, "reconcile_orphans", lambda: 0)
        monkeypatch.setattr(config, "WORKER_POLL_SECONDS", 0.02)
        w = worker.Worker()
        w.start()
        try:
            time.sleep(0.2)
            assert claims == []
            user.put("/api/server/worker", json={"enabled": True}, headers=PIN_HEADER)
            deadline = time.time() + 2
            while not claims and time.time() < deadline:
                time.sleep(0.02)
            assert claims, "switched on, the loop started claiming within a poll"
        finally:
            w.stop()

    def test_the_state_names_the_queue(self, user, repo, agent, agent_token, as_agent, switch_reset):
        run = _gated_run(user, repo, agent, agent_token, as_agent)
        user.post(f"/api/runs/{run['id']}/approve", headers=PIN_HEADER)
        state = user.get("/api/server/worker").json()
        assert state["queued"] >= 1
        assert state["running_run_id"] is None
        user.post(f"/api/runs/{run['id']}/deny")


# --------------------------------------------------------------------------- #
# what an existing install keeps
# --------------------------------------------------------------------------- #

class TestMigration:
    def test_a_pin_set_on_the_phone_row_is_carried_across_once(self, tmp_path):
        conn = sqlite3.connect(tmp_path / "old.db")
        conn.row_factory = sqlite3.Row
        conn.executescript(db.SCHEMA)
        for col, decl in (("pin_hash", "TEXT NOT NULL DEFAULT ''"),
                          ("pin_failures", "INTEGER NOT NULL DEFAULT 0"),
                          ("pin_locked", "INTEGER NOT NULL DEFAULT 0")):
            conn.execute(f"ALTER TABLE user_notify ADD COLUMN {col} {decl}")
        conn.execute("INSERT INTO user_notify (user_id, pin_hash, pin_failures, pin_locked, updated_at)"
                     " VALUES (7, 'scrypt$x$y', 2, 0, 't')")
        conn.execute("INSERT INTO user_notify (user_id, updated_at) VALUES (8, 't')")
        db._migrate(conn)
        rows = {r["user_id"]: dict(r) for r in conn.execute("SELECT * FROM user_pin")}
        assert set(rows) == {7}, "an account with no PIN gets no row"
        assert rows[7]["pin_hash"] == "scrypt$x$y" and rows[7]["failures"] == 2
        # Cleared since: the next boot must not bring the old hash back.
        conn.execute("UPDATE user_pin SET pin_hash='' WHERE user_id=7")
        db._migrate(conn)
        assert conn.execute("SELECT pin_hash FROM user_pin WHERE user_id=7").fetchone()[0] == ""
