"""Test fixtures.

The environment has to be pointed at a scratch data directory *before* gitit is
imported, because config reads it at import time. Every test therefore runs
against its own database and its own repo store, never the live one.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp(prefix="gitit-tests-"))
os.environ["GITIT_DATA_DIR"] = str(TMP)
os.environ["GITIT_DB_PATH"] = str(TMP / "gitit.db")
os.environ["GITIT_WORKER"] = "0"
os.environ["GITIT_USER"] = "tester"
os.environ["GITIT_PASSWORD"] = "hunter2"

from fastapi.testclient import TestClient        # noqa: E402
from gitit.main import app                       # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(TMP, ignore_errors=True)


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


@pytest.fixture()
def agent_token(user, agent, repo):
    """Factory: mint a token for the fixture agent with the given scopes."""
    def mint(scopes: list[str], repo_id: int | None = None) -> str:
        res = user.post(f"/api/agents/{agent['id']}/tokens",
                        json={"scopes": scopes, "repo_id": repo_id})
        assert res.status_code == 201, res.text
        return res.json()["token"]
    return mint


@pytest.fixture()
def as_agent(client):
    """Build a headers dict that authenticates as an agent token."""
    def headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}
    return headers
