"""The merge gate, live.

The one thing gatekeep does by itself that moves a default branch. What is
pinned: it needs both switches; it merges only on the second agreeing
sweep; a head or base that moved between the decision and the merge holds;
the cap holds; the audit row and the phone name the decision; and the
worker still never touches the default branch.
"""
from __future__ import annotations

import json

import pytest

from conftest import PIN_HEADER, ensure_pin
from gatekeep import config, gitcmd, mergegate, notify
from gatekeep.db import cursor, set_setting

from test_evidence import _git_dir, _push, _verify, priced_coder  # noqa: F401
from test_mergegate import _decisions, _land, _policy, _repo_row
from test_notify import bot, configured, linked  # noqa: F401
from test_pipeline import _head, open_issue, pulls_of, send
from test_risk import talker_cli  # noqa: F401


@pytest.fixture(autouse=True)
def quiet_queue(client):
    """Open pulls from other tests are closed first: live, the sweep would
    merge or hold them too, and count them against the cap."""
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
        conn.execute("UPDATE pulls SET state='closed' WHERE state='open'")
        set_setting(conn, mergegate.SETTING_MODE, "")
    yield
    with cursor() as conn:
        set_setting(conn, mergegate.SETTING_MODE, "")


def _go_live(user):
    res = user.put("/api/server/merge-gate", json={"mode": "live"}, headers=ensure_pin(user))
    assert res.status_code == 200, res.text
    assert res.json()["mode"] == "live"


def _pull_state(user, repo, number):
    return user.get(f"/api/repos/{repo['full_name']}/pulls/{number}").json()["pull"]


class TestTheSwitch:
    def test_live_needs_an_admin_and_the_pin(self, user, second_user):
        assert user.put("/api/server/merge-gate", json={"mode": "live"}).status_code in (401, 403, 428)
        ensure_pin(second_user, "correct horse")
        res = second_user.put("/api/server/merge-gate", json={"mode": "live"},
                              headers=PIN_HEADER)
        assert res.status_code == 403
        _go_live(user)
        feed = user.get("/api/audit").json()
        assert any(e["action"] == "server.merge_gate" and e["detail"] == "live"
                   for e in feed.get("events", feed if isinstance(feed, list) else []))

    def test_an_unknown_mode_is_refused(self, user):
        res = user.put("/api/server/merge-gate", json={"mode": "yolo"}, headers=ensure_pin(user))
        assert res.status_code == 400

    def test_there_is_no_environment_variable(self):
        assert not any(name.startswith("MERGE_GATE") and "MODE" in name for name in dir(config))


class TestALiveMerge:
    def test_both_switches_and_two_agreeing_sweeps(
            self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        before = _head(repo)
        issue, pull = _land(user, repo, agent, talker_cli)
        first = _decisions(pull["id"])[-1]
        assert first["decision"] == "merge" and first["mode"] == "live"
        assert _head(repo) == before, "the first merge decision is written and waited on"
        assert _pull_state(user, repo, pull["number"])["state"] == "open"

        mergegate.sweep()
        merged = _pull_state(user, repo, pull["number"])
        assert merged["state"] == "merged" and merged["merge_method"] == "merge"
        assert _head(repo) == merged["merge_sha"] != before
        row = _decisions(pull["id"])[-1]
        assert row["id"] == first["id"] and row["merge_sha"] == merged["merge_sha"]
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        entry = next(e for e in feed if e["action"] == "pull.auto_merge")
        assert entry["actor_kind"] == "system" and entry["actor_name"] == "pipeline"
        assert f"under gate decision #{first['id']}" in entry["detail"]
        assert not any(e["action"] == "pull.merge" for e in feed)
        # The card is done and the issue closed, exactly as a person's merge.
        assert user.get(f"/api/repos/{repo['full_name']}/issues/{issue['number']}"
                        ).json()["issue"]["state"] == "closed"
        commit = user.get(f"/api/repos/{repo['full_name']}/commits/{merged['merge_sha']}").json()
        assert commit["author"]["name"] in ("tester", "Tester")
        assert f"decision #{first['id']}" in commit["body"]

    def test_live_without_auto_merge_merges_nothing(
            self, user, repo, agent, priced_coder, talker_cli):
        _go_live(user)
        before = _head(repo)
        _, pull = _land(user, repo, agent, talker_cli)
        mergegate.sweep(); mergegate.sweep()
        assert _head(repo) == before
        assert _decisions(pull["id"])[-1]["decision"] == "hold"

    def test_auto_merge_without_live_merges_nothing(
            self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        before = _head(repo)
        _, pull = _land(user, repo, agent, talker_cli)
        mergegate.sweep(); mergegate.sweep()
        assert _head(repo) == before
        assert "dry run" in json.loads(_decisions(pull["id"])[-1]["reasons"])[0]

    def test_a_head_that_moved_between_decision_and_merge_holds(
            self, user, repo, agent, priced_coder, talker_cli, monkeypatch):
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        before = _head(repo)
        _, pull = _land(user, repo, agent, talker_cli)
        decision = _decisions(pull["id"])[-1]
        assert decision["decision"] == "merge"
        # The push lands after the decision and before the merge: the sweep's
        # fresh decision sees the moved head and holds; nothing merges.
        _push(repo, pull["head_branch"], "docs/late.md", "late\n")
        mergegate.sweep()
        assert _head(repo) == before
        assert _pull_state(user, repo, pull["number"])["state"] == "open"
        row = _decisions(pull["id"])[-1]
        assert row["decision"] == "hold" and row["head_sha"] != decision["head_sha"]

    def test_the_named_refs_are_checked_inside_the_merge_too(self, user, repo):
        """Below the gate: merge_branch refuses any pair but the one named."""
        gd = _git_dir(repo)
        base = repo["default_branch"]
        base_sha = gitcmd.resolve(gd, base)
        tip = gitcmd.commit_files(gd, "feature", {"docs/a.md": "a\n"}, "Someone", "s@x",
                                  "branch", parent=base_sha)
        with pytest.raises(gitcmd.RefMoved):
            gitcmd.merge_branch(gd, base, "feature", "merge", "m", "A", "a@x",
                                expect_head="0" * 40)
        with pytest.raises(gitcmd.RefMoved):
            gitcmd.merge_branch(gd, base, "feature", "merge", "m", "A", "a@x",
                                expect_head=tip, expect_base="0" * 40)
        sha = gitcmd.merge_branch(gd, base, "feature", "merge", "m", "A", "a@x",
                                  expect_head=tip, expect_base=base_sha)
        assert gitcmd.resolve(gd, base) == sha

    def test_a_base_that_moved_holds(self, user, repo, agent, priced_coder, talker_cli):
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        _, pull = _land(user, repo, agent, talker_cli)
        _push(repo, repo["default_branch"], "README.md", "moved\n")
        moved = _head(repo)
        mergegate.sweep()
        assert _head(repo) == moved
        assert _pull_state(user, repo, pull["number"])["state"] == "open"
        assert "behind the base" in " ".join(json.loads(_decisions(pull["id"])[-1]["reasons"]))

    def test_the_cap_holds_per_sweep(self, user, repo, agent, priced_coder, talker_cli,
                                     monkeypatch):
        """Two repositories, each with a pull the gate would merge, and a cap
        of one: the first sweep lands one, the next lands the other. Two
        pulls on one repository would not show the cap, because the first
        merge moves the base under the second and holds it."""
        import uuid
        monkeypatch.setattr(config, "MERGE_GATE_MAX", 1)
        other = user.post("/api/repos", json={"name": f"r{uuid.uuid4().hex[:8]}",
                                              "initialize": True}).json()
        _go_live(user)
        pulls = []
        for r in (repo, other):
            _policy(user, r, auto_merge=True)
            monkeypatch.setattr(config, "AGENT_CLI", str(priced_coder))
            _, pull = _land(user, r, agent, talker_cli)
            pulls.append((r, pull))
        mergegate.sweep()
        states = [_pull_state(user, r, p["number"])["state"] for r, p in pulls]
        assert states.count("merged") == 1, states
        mergegate.sweep()
        states = [_pull_state(user, r, p["number"])["state"] for r, p in pulls]
        assert states.count("merged") == 2, states

    def test_a_second_pull_on_the_same_repository_waits_behind_the_first(
            self, user, repo, agent, priced_coder, talker_cli, monkeypatch):
        """The first merge moves the base; the second pull is then behind it
        and the gate holds it until somebody brings it up to date."""
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        numbers = []
        for _ in range(2):
            monkeypatch.setattr(config, "AGENT_CLI", str(priced_coder))
            _, pull = _land(user, repo, agent, talker_cli)
            numbers.append(pull["number"])
        for _ in range(3):
            mergegate.sweep()
        states = [_pull_state(user, repo, n)["state"] for n in numbers]
        assert sorted(states) == ["merged", "open"]
        held = next(n for n in numbers if _pull_state(user, repo, n)["state"] == "open")
        page = user.get(f"/api/repos/{repo['full_name']}/pulls/{held}").json()
        assert "behind the base" in " ".join(page["gate"]["reasons"])

    def test_the_worker_still_never_writes_the_default_branch(
            self, user, repo, agent, priced_coder, talker_cli):
        """Rule 6 with the gate live: every merge is the sweep's, and the
        run that opened the pull left the default branch alone."""
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        before = _head(repo)
        _land(user, repo, agent, talker_cli)
        assert _head(repo) == before


class TestThePhoneHearsIt:
    def test_each_merge_is_one_title_level_message(
            self, linked, bot, repo, agent, priced_coder, talker_cli):
        user = linked
        assert user.patch("/api/notify", json={"events": {"merged": True}}).status_code == 200
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        _, pull = _land(user, repo, agent, talker_cli)
        mergegate.sweep()
        assert _pull_state(user, repo, pull["number"])["state"] == "merged"
        with cursor() as conn:
            # The sweep is instance-wide, so only this pull's message counts.
            rows = conn.execute(
                "SELECT * FROM notifications WHERE event='merged' AND url LIKE ? ORDER BY id",
                (f"%/{repo['name']}/pulls/{pull['number']}",)).fetchall()
        assert len(rows) == 1
        text = rows[0]["text"]
        assert "Merged by the gate" in text and f"#{pull['number']}" in text
        assert "risk low" in text and "decision #" in text
        assert rows[0]["run_id"] is None
        assert rows[0]["url"].endswith(f"/pulls/{pull['number']}")
        notify.deliver()
        sent = bot.sent()
        last = next(p for p in sent if "Merged by the gate" in p["text"])
        buttons = [b["text"] for row in (last.get("reply_markup") or {}).get("inline_keyboard", [])
                   for b in row]
        assert buttons == ["Open in gatekeep"]

    def test_switched_off_it_says_nothing(
            self, linked, bot, repo, agent, priced_coder, talker_cli):
        user = linked
        assert user.patch("/api/notify", json={"events": {"merged": False}}).status_code == 200
        _policy(user, repo, auto_merge=True)
        _go_live(user)
        _, pull = _land(user, repo, agent, talker_cli)
        mergegate.sweep()
        assert _pull_state(user, repo, pull["number"])["state"] == "merged"
        with cursor() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE event='merged' AND url LIKE ?",
                (f"%/{repo['name']}/pulls/{pull['number']}",)).fetchone()[0] == 0
