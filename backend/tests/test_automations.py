"""Automations: a saved task, fired on a trigger its owner chose.

The tests that matter are the ones bounding what fires unattended: an event
trigger must fire once for a burst, never on history, and never on the work it
just did itself; every write endpoint must refuse an agent token; and an
adopted copy must arrive with no authority to fire until a human grants it.
"""
from __future__ import annotations

import pytest

from gatekeep import automations, pipeline
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor, now


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


def _create(user, repo, **overrides):
    body = {
        "repo_id": repo["id"], "name": "Morning report", "task": "Report on project_x",
        "stage": "implement", "trigger_kind": "daily", "trigger_event": "",
        "run_time": "09:00", "enabled": True,
    }
    body.update(overrides)
    res = user.post("/api/automations", json=body)
    assert res.status_code == 201, res.text
    return res.json()


def _row(automation_id: int):
    with cursor() as conn:
        return conn.execute("SELECT * FROM automations WHERE id=?",
                            (automation_id,)).fetchone()


def _audit(action: str, repo_id: int, actor_kind: str = "user") -> None:
    """The shortest path to an event an event-triggered automation can watch
    for: write the audit_log row directly rather than driving a whole push or
    pull-request flow."""
    with cursor() as conn:
        conn.execute(
            """INSERT INTO audit_log (ts, actor_kind, actor_id, actor_name, owner_id,
                                      repo_id, action, detail)
               VALUES (?,?,?,?,?,?,?,?)""",
            (now(), actor_kind, None, "tester", None, repo_id, action, ""))


def _set_implement_agent(user, repo, agent) -> None:
    res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                   json={"implement_agent_id": agent["id"]})
    assert res.status_code == 200, res.text


# --------------------------------------------------------------------------- #
# compute_next
# --------------------------------------------------------------------------- #

def test_compute_next_is_today_or_tomorrow():
    after = "2026-01-01T08:00:00Z"
    assert automations.compute_next("10:00", after) == "2026-01-01T10:00:00Z"
    assert automations.compute_next("07:00", after) == "2026-01-02T07:00:00Z"
    assert automations.compute_next("08:00", after) > after


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #

def test_trigger_and_stage_and_time_are_validated(user, repo):
    a = _create(user, repo)
    for body in (
        {"repo_id": repo["id"], "name": "x", "task": "y", "run_time": "9:00"},
        {"repo_id": repo["id"], "name": "x", "task": "y", "stage": "review"},
        {"repo_id": repo["id"], "name": "x", "task": "y", "trigger_kind": "weekly"},
        {"repo_id": repo["id"], "name": "x", "task": "y",
         "trigger_kind": "event", "trigger_event": "merge"},
    ):
        assert user.post("/api/automations", json=body).status_code == 400

    for patch in (
        {"run_time": "9:00"},
        {"stage": "review"},
        {"trigger_kind": "weekly"},
        {"trigger_kind": "event", "trigger_event": "merge"},
    ):
        assert user.patch(f"/api/automations/{a['id']}", json=patch).status_code == 400


def test_daily_schedules_and_event_and_manual_do_not(user, repo):
    daily = _create(user, repo, name="d", trigger_kind="daily")
    event = _create(user, repo, name="e", trigger_kind="event", trigger_event="push")
    manual = _create(user, repo, name="m", trigger_kind="manual")

    assert daily["next_run_at"] is not None
    assert event["next_run_at"] is None
    assert manual["next_run_at"] is None

    assert _row(daily["id"])["last_event_id"] is None
    assert _row(event["id"])["last_event_id"] is not None
    assert _row(manual["id"])["last_event_id"] is None


def test_create_requires_a_repository_you_own(user, second_user):
    theirs = second_user.post("/api/repos",
                              json={"name": "theirs", "initialize": True}).json()
    res = user.post("/api/automations",
                    json={"repo_id": theirs["id"], "name": "x", "task": "y"})
    assert res.status_code == 404


# --------------------------------------------------------------------------- #
# firing
# --------------------------------------------------------------------------- #

def test_fire_files_an_issue_and_dispatches(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    a = _create(user, repo)

    with cursor() as conn:
        row = conn.execute("SELECT * FROM automations WHERE id=?", (a["id"],)).fetchone()
        automations.fire(conn, row)

    issues = user.get(f"/api/repos/{repo['full_name']}/issues").json()["issues"]
    assert any(i["title"] == a["name"] for i in issues)

    board = user.get(f"/api/repos/{repo['full_name']}/board").json()
    assert any(c["title"] == a["name"] for c in board["cards"])

    with cursor() as conn:
        run = conn.execute("SELECT * FROM agent_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["stage"] == "implement"

    updated = _row(a["id"])
    assert updated["last_run_at"] is not None
    assert updated["next_run_at"] is not None


def test_event_trigger_fires_once_per_burst(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    a = _create(user, repo, trigger_kind="event", trigger_event="issue_open")

    for _ in range(3):
        _audit("issue.open", repo["id"])

    with cursor() as conn:
        max_id = conn.execute(
            "SELECT MAX(id) FROM audit_log WHERE repo_id=? AND action='issue.open'",
            (repo["id"],)).fetchone()[0]

    assert automations.sweep() == 1

    updated = _row(a["id"])
    assert updated["last_event_id"] == max_id
    assert updated["last_run_at"] is not None

    with cursor() as conn:
        run_count = conn.execute("SELECT COUNT(*) FROM agent_runs WHERE repo_id=?",
                                 (repo["id"],)).fetchone()[0]
    assert run_count == 1


def test_event_trigger_ignores_its_own_work(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    a = _create(user, repo, trigger_kind="event", trigger_event="issue_open")
    assert automations.sweep() == 0  # nothing has happened yet

    _audit("issue.open", repo["id"])  # a person's own issue
    assert automations.sweep() == 1   # fires, and files its own issue.open

    assert automations.sweep() == 0   # its own issue does not retrigger it
    assert _row(a["id"])["last_run_at"] is not None


def test_event_trigger_ignores_history(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    _audit("issue.open", repo["id"])  # history, before the automation exists
    _create(user, repo, trigger_kind="event", trigger_event="issue_open")
    assert automations.sweep() == 0


def test_manual_never_fires_on_a_sweep(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    a = _create(user, repo, trigger_kind="manual")
    _audit("issue.open", repo["id"])
    _audit("git.push", repo["id"])
    _audit("pull.open", repo["id"])
    assert automations.sweep() == 0
    assert _row(a["id"])["last_run_at"] is None


def test_fire_on_a_deleted_repo_disables_itself(user, repo):
    a = _create(user, repo)
    row = _row(a["id"])
    with cursor() as conn:
        conn.execute("DELETE FROM repos WHERE id=?", (repo["id"],))
    with cursor() as conn:
        automations.fire(conn, row)
    assert _row(a["id"])["enabled"] == 0
    with cursor() as conn:
        entry = conn.execute(
            "SELECT * FROM audit_log WHERE action='automation.disable' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert entry is not None
    assert entry["actor_kind"] == "system"


def test_fire_comments_when_dispatch_refuses(user, repo, monkeypatch):
    a = _create(user, repo)

    def boom(*args, **kwargs):
        raise ValueError("no agent for the implement stage")
    monkeypatch.setattr(pipeline, "dispatch_stage", boom)

    with cursor() as conn:
        row = conn.execute("SELECT * FROM automations WHERE id=?", (a["id"],)).fetchone()
        automations.fire(conn, row)

    issues = user.get(f"/api/repos/{repo['full_name']}/issues").json()["issues"]
    issue = next(i for i in issues if i["title"] == a["name"])
    detail = user.get(f"/api/repos/{repo['full_name']}/issues/{issue['number']}").json()
    assert any("could not start a run" in c["body"] for c in detail["comments"])

    updated = _row(a["id"])
    assert updated["last_run_at"] is not None
    assert updated["next_run_at"] is not None


def test_sweep_skips_disabled_and_repoless_and_survives_one_bad_row(user, repo, agent, monkeypatch):
    _set_implement_agent(user, repo, agent)
    disabled = _create(user, repo, name="disabled", enabled=False)
    repoless = _create(user, repo, name="repoless")
    with cursor() as conn:
        conn.execute("UPDATE automations SET repo_id=NULL WHERE id=?", (repoless["id"],))
    bad = _create(user, repo, name="bad")
    good = _create(user, repo, name="good")

    past = "2000-01-01T00:00:00Z"
    with cursor() as conn:
        conn.execute(
            "UPDATE automations SET next_run_at=? WHERE id IN (?,?,?,?)",
            (past, disabled["id"], repoless["id"], bad["id"], good["id"]))

    original_fire = automations.fire

    def flaky(conn, row, event_id=None):
        if row["id"] == bad["id"]:
            raise RuntimeError("kaboom")
        return original_fire(conn, row, event_id=event_id)
    monkeypatch.setattr(automations, "fire", flaky)

    assert automations.sweep() == 1

    assert _row(disabled["id"])["last_run_at"] is None
    assert _row(repoless["id"])["last_run_at"] is None
    assert _row(bad["id"])["last_run_at"] is None
    assert _row(good["id"])["last_run_at"] is not None


def test_editing_recomputes_the_schedule_and_the_cursor(user, repo):
    a = _create(user, repo, trigger_kind="daily")
    assert a["next_run_at"] is not None

    to_event = user.patch(f"/api/automations/{a['id']}",
                          json={"trigger_kind": "event", "trigger_event": "push"}).json()
    assert to_event["next_run_at"] is None
    assert _row(a["id"])["last_event_id"] is not None

    to_manual = user.patch(f"/api/automations/{a['id']}", json={"trigger_kind": "manual"}).json()
    assert to_manual["next_run_at"] is None
    assert _row(a["id"])["last_event_id"] is None

    to_daily = user.patch(f"/api/automations/{a['id']}",
                          json={"trigger_kind": "daily", "run_time": "10:15"}).json()
    assert to_daily["next_run_at"] is not None
    assert _row(a["id"])["last_event_id"] is None


def test_patch_with_an_explicit_null_enabled_does_not_crash(user, repo):
    a = _create(user, repo, enabled=True)
    res = user.patch(f"/api/automations/{a['id']}", json={"enabled": None})
    assert res.status_code == 200, res.text
    assert _row(a["id"])["enabled"] == 1


def test_run_now_works_for_every_trigger_kind(user, repo, agent):
    _set_implement_agent(user, repo, agent)
    for kind, event in (("daily", ""), ("event", "push"), ("manual", "")):
        a = _create(user, repo, name=f"auto-{kind}", trigger_kind=kind, trigger_event=event)
        res = user.post(f"/api/automations/{a['id']}/run")
        assert res.status_code == 202, res.text
        assert res.json()["last_run_at"] is not None


def test_run_now_without_a_repo_is_400(user, repo):
    a = _create(user, repo)
    user.patch(f"/api/automations/{a['id']}", json={"repo_id": None})
    res = user.post(f"/api/automations/{a['id']}/run")
    assert res.status_code == 400


# --------------------------------------------------------------------------- #
# sharing and adopting
# --------------------------------------------------------------------------- #

def test_adopt_arrives_closed(user, repo, second_user):
    a = _create(user, repo, trigger_kind="event", trigger_event="push")
    assert user.put(f"/api/automations/{a['id']}/publish",
                    json={"published": True, "topics": ["ops"]}).status_code == 200

    res = second_user.post(f"/api/automations/{a['id']}/adopt")
    assert res.status_code == 201, res.text
    copy = res.json()

    assert copy["repo_id"] is None
    assert copy["enabled"] is False
    assert copy["published"] is False
    assert copy["origin_id"] == a["id"]
    assert copy["trigger_kind"] == "event"
    assert copy["trigger_event"] == "push"
    assert copy["last_run_at"] is None
    assert copy["next_run_at"] is None
    assert _row(copy["id"])["last_event_id"] is None


def test_adopting_your_own_is_409(user, repo):
    a = _create(user, repo)
    user.put(f"/api/automations/{a['id']}/publish", json={"published": True, "topics": []})
    assert user.post(f"/api/automations/{a['id']}/adopt").status_code == 409


def test_unpublished_belonging_to_another_is_404(user, repo, second_user):
    a = _create(user, repo)
    assert second_user.post(f"/api/automations/{a['id']}/adopt").status_code == 404
    assert second_user.get(f"/api/automations/{a['id']}").status_code == 404


def test_catalog_hides_the_owners_business(user, repo, second_user):
    a = _create(user, repo)
    user.put(f"/api/automations/{a['id']}/publish", json={"published": True, "topics": ["x"]})
    listing = second_user.get("/api/automations?scope=community").json()["automations"]
    row = next(r for r in listing if r["id"] == a["id"])
    for key in ("repo_id", "repo_name", "enabled", "last_run_at", "next_run_at", "last_event_id"):
        assert key not in row


# --------------------------------------------------------------------------- #
# agents: read yes, write never
# --------------------------------------------------------------------------- #

def test_agent_token_can_read_but_never_write(user, repo, agent_token, as_agent):
    headers = as_agent(agent_token(list(ALL_SCOPES)))
    assert user.get("/api/automations", headers=headers).status_code == 200

    body = {"repo_id": repo["id"], "name": "x", "task": "y"}
    assert user.post("/api/automations", json=body, headers=headers).status_code == 403

    a = _create(user, repo)
    assert user.patch(f"/api/automations/{a['id']}", json={"name": "z"},
                      headers=headers).status_code == 403
    assert user.put(f"/api/automations/{a['id']}/publish",
                    json={"published": True, "topics": []}, headers=headers).status_code == 403
    assert user.post(f"/api/automations/{a['id']}/adopt", headers=headers).status_code == 403
    assert user.post(f"/api/automations/{a['id']}/run", headers=headers).status_code == 403
    assert user.delete(f"/api/automations/{a['id']}", headers=headers).status_code == 403


def test_every_write_is_audited(user, repo, second_user):
    a = _create(user, repo)
    user.patch(f"/api/automations/{a['id']}", json={"name": "renamed"})
    user.put(f"/api/automations/{a['id']}/publish", json={"published": True, "topics": []})
    second_user.post(f"/api/automations/{a['id']}/adopt")
    user.post(f"/api/automations/{a['id']}/run")
    user.delete(f"/api/automations/{a['id']}")

    with cursor() as conn:
        actions = {r["action"] for r in conn.execute(
            "SELECT DISTINCT action FROM audit_log WHERE action LIKE 'automation.%'")}
    for action in ("automation.create", "automation.edit", "automation.delete",
                   "automation.publish", "automation.adopt", "automation.run_now"):
        assert action in actions
