"""Test fixtures.

The environment has to be pointed at a scratch data directory *before* gatekeep is
imported, because config reads it at import time. Every test therefore runs
against its own database and its own repo store, never the live one.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="gatekeep-tests-"))
os.environ["GATEKEEP_DATA_DIR"] = str(TMP)
os.environ["GATEKEEP_DB_PATH"] = str(TMP / "gatekeep.db")
os.environ["GATEKEEP_WORKER"] = "0"
# The automations scheduler is a real daemon thread over the same DB. Tests
# call automations.sweep() themselves; a live thread ticking every 30s would
# race those calls and fire whatever a test left enabled with a past due time.
os.environ["GATEKEEP_AUTOMATIONS"] = "0"
os.environ["GATEKEEP_USER"] = "tester"
os.environ["GATEKEEP_PASSWORD"] = "hunter2"
# The suite predates server accounts and pins gatekeep's own passwords; the tests
# for system auth switch it on themselves. sudo is /bin/false so nothing here can
# ever reach the real one, and the account-side helper runs on this interpreter.
os.environ["GATEKEEP_AUTH"] = "password"
os.environ["GATEKEEP_SUDO"] = "/bin/false"
os.environ["GATEKEEP_HOST_PYTHON"] = sys.executable
# Nothing in the suite may reach Telegram: the API base is a port nothing
# listens on, and the delivery threads are off so tests drive the outbox and
# the poll by hand. Tests that need a bot start faketelegram and point at it.
os.environ["GATEKEEP_TELEGRAM_API"] = "http://127.0.0.1:9"
os.environ["GATEKEEP_NOTIFY"] = "0"
# Nor may it reach Anthropic for an account's usage: same dead port.
os.environ["GATEKEEP_CLAUDE_OAUTH_API"] = "http://127.0.0.1:9"
# Nor Microsoft for a mailbox sign-in: same dead port, and a fake for the one
# test that walks the flow.
os.environ["GATEKEEP_MS_OAUTH_API"] = "http://127.0.0.1:9"
# Nor the real tailscale daemon: the binary is /bin/false until a test swaps in
# its stub, deployments are off, and the deployer thread ticks once at boot
# and then sleeps — tests call deploy.sweep() by hand.
os.environ["GATEKEEP_TAILSCALE_BIN"] = "/bin/false"
os.environ["GATEKEEP_DEPLOY"] = "0"
os.environ["GATEKEEP_DEPLOY_POLL"] = "3600"

from fastapi.testclient import TestClient        # noqa: E402
from gatekeep import hostaccount                    # noqa: E402
from gatekeep.main import app                       # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TMP, ignore_errors=True)


@pytest.fixture(autouse=True)
def never_real_pam(monkeypatch):
    """A test must never put a password to this machine's PAM stack: it would be
    a real authentication attempt against a real account, logged and counted."""
    def refuse(account, password):
        raise AssertionError("a test reached the real PAM check")
    monkeypatch.setattr(hostaccount, "pam_check", refuse)
    hostaccount.forget()
    yield
    hostaccount.forget()


@pytest.fixture()
def client():
    """A client with the app's lifespan run, so the schema and user exist."""
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def user(client):
    """Logged-in browser session."""
    res = client.post("/api/login", json={"username": "tester", "password": "hunter2"})
    assert res.status_code == 200, res.text
    return client


@pytest.fixture()
def repo(user):
    """A fresh repo per test, seeded so it has a commit to branch from."""
    import uuid
    name = f"r{uuid.uuid4().hex[:8]}"
    res = user.post("/api/repos", json={
        "name": name, "description": "fixture repo", "initialize": True})
    assert res.status_code == 201, res.text
    return res.json()


@pytest.fixture()
def agent(user):
    import uuid
    res = user.post("/api/agents", json={
        "name": f"a{uuid.uuid4().hex[:8]}", "description": "fixture agent"})
    assert res.status_code == 201, res.text
    return res.json()


PIN = "246810"
PIN_HEADER = {"X-Gatekeep-Pin": PIN}


def ensure_pin(client, password: str = "hunter2") -> dict[str, str]:
    """Leave this account's PIN at PIN and return the header that presents it.

    The database outlives one test, so an earlier test may have changed or
    locked it: prove the current PIN if it is ours, else fall back to the
    password, which is what a person would do.
    """
    res = client.put("/api/pin", json={"pin": PIN, "current_pin": PIN})
    if res.status_code != 200:
        res = client.put("/api/pin", json={"pin": PIN, "password": password})
    assert res.status_code == 200, res.text
    return PIN_HEADER


def mint(client, agent_id: int, scopes: list[str], repo_id: int | None = None,
         password: str = "hunter2") -> dict:
    """Mint a token as this client the way a person does: PIN in hand."""
    res = client.post(f"/api/agents/{agent_id}/tokens",
                      json={"scopes": scopes, "repo_id": repo_id},
                      headers=ensure_pin(client, password))
    assert res.status_code == 201, res.text
    return res.json()


@pytest.fixture()
def pin(user):
    """The tester's PIN, set, and the header that presents it. Approving a run,
    minting a token and deleting a repo all ask for it now."""
    return ensure_pin(user)


@pytest.fixture()
def agent_token(user, agent, repo, pin):
    """Factory: mint a token for the fixture agent with the given scopes."""
    def mint(scopes: list[str], repo_id: int | None = None) -> str:
        res = user.post(f"/api/agents/{agent['id']}/tokens",
                        json={"scopes": scopes, "repo_id": repo_id}, headers=pin)
        assert res.status_code == 201, res.text
        return res.json()["token"]
    return mint


@pytest.fixture()
def as_agent(client):
    """Build a headers dict that authenticates as an agent token."""
    def headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}
    return headers


@pytest.fixture()
def new_user(user):
    """Factory: another non-admin account, signed in on its own client.

    Its own TestClient on purpose: `user` and `client` share one cookie jar, so
    logging in here would silently replace the first session instead of
    standing beside it.
    """
    import uuid

    def make():
        name = f"u{uuid.uuid4().hex[:8]}"
        res = user.post("/api/users", json={"username": name, "password": "correct horse"})
        assert res.status_code == 201, res.text
        other = TestClient(app)
        res = other.post("/api/login", json={"username": name, "password": "correct horse"})
        assert res.status_code == 200, res.text
        other.username = name  # type: ignore[attr-defined]
        return other
    return make


@pytest.fixture()
def second_user(new_user):
    return new_user()
