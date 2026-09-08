"""Quick start previews.

The start command is real host execution, so these tests run a real server —
``python -m http.server`` against the preview's own checkout. That is the point:
the interesting failures are a process that never binds, a proxy that mangles a
response, and a worktree left behind, and none of them show up against a mock.
"""
from __future__ import annotations

import sys
import time

import pytest

from gitit import config, preview

# Serves the checked-out worktree. $PORT comes from the environment gitit sets,
# which is also what a real repo's command is expected to read.
SERVE = f"{sys.executable} -m http.server $PORT --bind 127.0.0.1"


@pytest.fixture(autouse=True)
def quick_boot(monkeypatch):
    """A test should not wait a minute and a half to learn a command is broken."""
    monkeypatch.setattr(config, "PREVIEW_BOOT_SECONDS", 15)


@pytest.fixture()
def previewable(user, repo):
    """A repo whose start command serves its own checkout."""
    res = user.put(f"/api/repos/{repo['owner']}/{repo['name']}/preview-cmd",
                   json={"preview_cmd": SERVE})
    assert res.status_code == 200, res.text
    return repo


def start(user, repo, ref=None):
    res = user.post(f"/api/repos/{repo['owner']}/{repo['name']}/previews",
                    json={"ref": ref or repo["default_branch"]})
    assert res.status_code == 201, res.text
    return res.json()


def wait_running(user, repo, preview_id, timeout=25):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        res = user.get(f"/api/repos/{repo['owner']}/{repo['name']}/previews")
        assert res.status_code == 200, res.text
        last = next(p for p in res.json()["previews"] if p["id"] == preview_id)
        if last["status"] != "starting":
            return last
        time.sleep(0.2)
    return last


def stop(user, repo, preview_id):
    user.delete(f"/api/repos/{repo['owner']}/{repo['name']}/previews/{preview_id}")


# --------------------------------------------------------------------------- #
# authority
# --------------------------------------------------------------------------- #

def test_setting_the_start_command_is_human_only(user, repo, agent_token, as_agent):
    """Rule 1: it is arbitrary host execution, so no scope reaches it."""
    from gitit.auth import ALL_SCOPES
    token = agent_token(list(ALL_SCOPES))
    res = user.put(f"/api/repos/{repo['owner']}/{repo['name']}/preview-cmd",
                   json={"preview_cmd": "echo hi"}, headers=as_agent(token))
    assert res.status_code == 403
    assert "signed-in user" in res.json()["detail"]


def test_starting_a_preview_is_human_only(user, previewable, agent_token, as_agent):
    """There is no preview scope on purpose — an agent cannot start a server."""
    from gitit.auth import ALL_SCOPES
    token = agent_token(list(ALL_SCOPES))
    res = user.post(
        f"/api/repos/{previewable['owner']}/{previewable['name']}/previews",
        json={"ref": previewable["default_branch"]}, headers=as_agent(token))
    assert res.status_code == 403


def test_no_preview_scope_was_added(user):
    """A new capability would need its own scope (rule 3). This one has none,
    because it is not an agent capability at all."""
    from gitit.auth import ALL_SCOPES
    assert not [s for s in ALL_SCOPES if "preview" in s]


def test_start_command_is_owner_only_in_the_repo_payload(user, previewable, client):
    """Same treatment as verify_cmd: it can name local paths."""
    owner_view = user.get(
        f"/api/repos/{previewable['owner']}/{previewable['name']}").json()
    assert owner_view["preview_cmd"] == SERVE

    user.post("/api/logout")
    public = client.get(f"/api/repos/{previewable['owner']}/{previewable['name']}")
    assert public.status_code == 200
    assert "preview_cmd" not in public.json()


def test_starting_without_a_command_is_refused(user, repo):
    res = user.post(f"/api/repos/{repo['owner']}/{repo['name']}/previews",
                    json={"ref": repo["default_branch"]})
    assert res.status_code == 400
    assert "no start command" in res.json()["detail"]


def test_starting_an_unknown_ref_is_refused(user, previewable):
    res = user.post(
        f"/api/repos/{previewable['owner']}/{previewable['name']}/previews",
        json={"ref": "no-such-branch"})
    assert res.status_code == 400
    assert "no such ref" in res.json()["detail"]


# --------------------------------------------------------------------------- #
# the round trip
# --------------------------------------------------------------------------- #

def test_a_preview_serves_the_ref_through_the_proxy(user, previewable):
    started = start(user, previewable)
    try:
        row = wait_running(user, previewable, started["id"])
        assert row["status"] == "running", row["detail"]

        res = user.get(f"/preview/{started['id']}/")
        assert res.status_code == 200
        # http.server lists the checkout, so the seeded README proves the proxy
        # reached this ref's own worktree and not something else.
        assert "README.md" in res.text
    finally:
        stop(user, previewable, started["id"])


def test_absolute_paths_are_routed_back_by_the_referrer(user, previewable):
    """The bit that makes real apps work: `<link href="/style.css">` inside a
    preview asks gitit for /style.css, and has to come back here."""
    started = start(user, previewable)
    try:
        assert wait_running(user, previewable, started["id"])["status"] == "running"

        res = user.get("/README.md",
                       headers={"referer": f"http://testserver/preview/{started['id']}/"})
        assert res.status_code == 200
        assert "fixture repo" in res.text

        # Without the referrer the same path is gitit's, not the preview's.
        plain = user.get("/README.md")
        assert "fixture repo" not in plain.text
    finally:
        stop(user, previewable, started["id"])


def test_an_app_owns_its_own_api_path(user, previewable):
    """/api/… from inside a preview belongs to the app, not to gitit.

    sample-app calls ``/api/stations``; nearly every real app has an /api.
    Reserving gitit's prefixes here would answer those calls with the SPA and
    break the page while looking like it worked.
    """
    started = start(user, previewable)
    try:
        wait_running(user, previewable, started["id"])
        referred = user.get(
            "/api/health",
            headers={"referer": f"http://testserver/preview/{started['id']}/"})
        # http.server has no /api/health, and that 404 is the proof: the request
        # reached the preview instead of gitit's own healthy endpoint.
        assert referred.status_code == 404

        assert user.get("/api/health").json()["service"] == "gitit"
    finally:
        stop(user, previewable, started["id"])


def test_a_preview_cannot_call_the_gitit_api_from_its_own_pages(user, previewable):
    """The same rule read as a boundary: a branch's code gets no purchase on
    the forge running it, because its own referrer sends it back to itself."""
    started = start(user, previewable)
    try:
        wait_running(user, previewable, started["id"])
        res = user.get("/api/agents",
                       headers={"referer": f"http://testserver/preview/{started['id']}/x"})
        assert res.status_code == 404
        assert "agents" not in res.text
    finally:
        stop(user, previewable, started["id"])


def test_the_preview_never_sees_the_gitit_session_cookie(user, previewable):
    from gitit.auth import SESSION_COOKIE
    scrubbed = preview._scrub_cookie(f"{SESSION_COOKIE}=secret; theirs=fine")
    assert SESSION_COOKIE not in scrubbed
    assert "theirs=fine" in scrubbed


def test_redirects_stay_inside_the_proxy():
    assert preview.rewrite_location("/login", 7) == "/preview/7/login"
    assert preview.rewrite_location("http://127.0.0.1:8901/x", 7) == "/preview/7/x"
    # Already prefixed, and genuinely elsewhere: both left alone.
    assert preview.rewrite_location("/preview/7/login", 7) == "/preview/7/login"
    assert preview.rewrite_location("https://example.com/x", 7) == "https://example.com/x"


# --------------------------------------------------------------------------- #
# the checkout
# --------------------------------------------------------------------------- #

def test_a_preview_leaves_no_branch_behind(user, previewable):
    """A preview checks out detached, so it cannot move the ref it is showing."""
    before = user.get(
        f"/api/repos/{previewable['owner']}/{previewable['name']}/branches").json()
    started = start(user, previewable)
    try:
        wait_running(user, previewable, started["id"])
        during = user.get(
            f"/api/repos/{previewable['owner']}/{previewable['name']}/branches").json()
        assert [b["name"] for b in during["branches"]] == \
               [b["name"] for b in before["branches"]]
        assert [b["sha"] for b in during["branches"]] == \
               [b["sha"] for b in before["branches"]]
    finally:
        stop(user, previewable, started["id"])


def test_stopping_removes_the_worktree_and_closes_the_proxy(user, previewable):
    started = start(user, previewable)
    wait_running(user, previewable, started["id"])
    worktree = config.PREVIEW_DIR / f"preview-{started['id']}"
    assert worktree.is_dir()

    res = user.delete(
        f"/api/repos/{previewable['owner']}/{previewable['name']}/previews/{started['id']}")
    assert res.status_code == 200
    assert res.json()["status"] == "stopped"
    assert not worktree.exists()

    # 409, not 404: the preview exists, it is just not one you can look at.
    assert user.get(f"/preview/{started['id']}/").status_code == 409


def test_removal_refuses_a_path_outside_the_preview_store(tmp_path):
    """The same guard gitcmd.delete_repo carries, for the same reason (rule 10)."""
    assert not preview._under_preview_dir(tmp_path)
    assert preview._under_preview_dir(config.PREVIEW_DIR / "preview-1")


def test_restarting_the_same_ref_replaces_the_running_one(user, previewable):
    first = start(user, previewable)
    wait_running(user, previewable, first["id"])
    second = start(user, previewable)
    try:
        # Same ref at the same commit hands back what is already up rather than
        # racing a second server onto a second port for one branch.
        assert second["id"] == first["id"]
    finally:
        stop(user, previewable, first["id"])


def test_the_concurrency_cap_holds(user, previewable, monkeypatch):
    monkeypatch.setattr(config, "PREVIEW_MAX", 1)
    started = start(user, previewable)
    try:
        wait_running(user, previewable, started["id"])
        # A different repo, so it is not the same-ref reuse path.
        other = user.post("/api/repos", json={"name": "cap-check", "initialize": True})
        assert other.status_code == 201, other.text
        user.put("/api/repos/tester/cap-check/preview-cmd", json={"preview_cmd": SERVE})
        res = user.post("/api/repos/tester/cap-check/previews", json={"ref": "main"})
        assert res.status_code == 400
        assert "cap is 1" in res.json()["detail"]
    finally:
        stop(user, previewable, started["id"])


# --------------------------------------------------------------------------- #
# failure is reported, not swallowed
# --------------------------------------------------------------------------- #

def test_a_command_that_never_binds_fails_with_its_log(user, repo, monkeypatch):
    monkeypatch.setattr(config, "PREVIEW_BOOT_SECONDS", 2)
    user.put(f"/api/repos/{repo['owner']}/{repo['name']}/preview-cmd",
             json={"preview_cmd": "echo 'nope, not a server' >&2; sleep 30"})
    started = start(user, repo)
    try:
        row = wait_running(user, repo, started["id"], timeout=20)
        assert row["status"] == "failed", row
        assert "did not accept a connection" in row["detail"]

        log = user.get(
            f"/api/repos/{repo['owner']}/{repo['name']}/previews/{started['id']}/log")
        assert log.status_code == 200
        assert "nope, not a server" in log.json()["log"]
    finally:
        stop(user, repo, started["id"])


def test_a_command_that_exits_is_reported_as_exited(user, repo):
    user.put(f"/api/repos/{repo['owner']}/{repo['name']}/preview-cmd",
             json={"preview_cmd": "exit 3"})
    started = start(user, repo)
    row = wait_running(user, repo, started["id"], timeout=20)
    assert row["status"] == "exited"
    assert row["exit_code"] == 3


def test_the_log_is_owner_only(user, previewable, agent_token, as_agent):
    from gitit.auth import ALL_SCOPES
    started = start(user, previewable)
    try:
        token = agent_token(list(ALL_SCOPES))
        res = user.get(
            f"/api/repos/{previewable['owner']}/{previewable['name']}"
            f"/previews/{started['id']}/log", headers=as_agent(token))
        assert res.status_code == 403
    finally:
        stop(user, previewable, started["id"])


def test_the_proxy_refuses_anyone_but_the_owner(user, previewable, client):
    """A live process is not repository content — a public repo does not
    publish the server, and an unknown viewer gets a 404, not a 403 (rule 4)."""
    started = start(user, previewable)
    try:
        wait_running(user, previewable, started["id"])
        user.post("/api/logout")
        res = client.get(f"/preview/{started['id']}/")
        assert res.status_code == 404
    finally:
        client.post("/api/login", json={"username": "tester", "password": "hunter2"})
        stop(client, previewable, started["id"])
