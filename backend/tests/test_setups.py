"""Setups in Community Tools: a repository's pipeline as a recipe."""
from __future__ import annotations

import uuid

import pytest

from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor


def _role_id(user, slug):
    return next(r for r in user.get("/api/roles").json()["roles"] if r["slug"] == slug)["id"]


def _wired(user, repo, agent):
    """A repository with a real setup: an implement agent on a role, a verify
    command, notes, a budget and a renamed column."""
    user.patch(f"/api/agents/{agent['id']}", json={"role_id": _role_id(user, "implement")})
    res = user.put(f"/api/repos/{repo['full_name']}/board/pipeline",
                   json={"implement_agent_id": agent["id"]})
    assert res.status_code == 200, res.text
    board = user.get(f"/api/repos/{repo['full_name']}/board").json()
    doing = next(c for c in board["columns"] if c["role"] == "doing")
    user.patch(f"/api/repos/{repo['full_name']}/board/columns/{doing['id']}",
               json={"name": "Cooking", "wip_limit": 2})
    user.put(f"/api/repos/{repo['full_name']}/verify-cmd", json={"verify_cmd": "make test"})
    user.put(f"/api/repos/{repo['full_name']}/agent-notes",
             json={"agent_notes": "Run make test. NOTE-MARK"})
    user.put(f"/api/repos/{repo['full_name']}/budget", json={"budget_usd_month": 12})
    return board


def _publish(user, repo, topics=("python", "cli")):
    res = user.put(f"/api/setups/{repo['full_name']}/publish",
                   json={"published": True, "topics": list(topics)})
    assert res.status_code == 200, res.text
    return res.json()


def _new_repo(client, prefix="t"):
    res = client.post("/api/repos", json={"name": f"{prefix}{uuid.uuid4().hex[:6]}",
                                          "initialize": True})
    assert res.status_code == 201, res.text
    return res.json()


class TestPublishing:
    def test_a_published_setup_describes_the_pipeline(self, user, repo, agent):
        _wired(user, repo, agent)
        got = _publish(user, repo)
        assert got["published"] and got["topics"] == ["python", "cli"]
        assert [c["name"] for c in got["columns"]][2] == "Cooking"
        assert got["columns"][2]["wip_limit"] == 2
        assert got["stages"]["implement"]["role"]["slug"] == "implement"
        assert "system_prompt" in got["stages"]["implement"]["role"]
        assert got["stages"]["spec"] is None
        assert got["has_verify_cmd"] and not got["has_setup_cmd"]
        assert "verify_cmd" not in got, "the command itself never appears"
        assert "NOTE-MARK" in got["agent_notes"]
        assert got["budget_usd_month"] == 12
        feed = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "repo.setup_publish" for e in feed)

    def test_it_is_listed_to_others_and_apart_to_you(self, user, repo, agent, second_user):
        _wired(user, repo, agent)
        _publish(user, repo, ("shared-setup",))
        theirs = second_user.get("/api/setups?topic=shared-setup").json()
        assert [s["repo_id"] for s in theirs["setups"]] == [repo["id"]]
        assert "system_prompt" not in theirs["setups"][0]["stages"]["implement"]["role"], \
            "the list is light; the detail carries the instructions"
        assert theirs["topics"][0]["name"] == "shared-setup"
        mine = user.get("/api/setups?topic=shared-setup").json()
        assert mine["setups"] == [], "never listed back to you"
        assert repo["id"] in [s["repo_id"] for s in mine["yours"]]
        detail = second_user.get(f"/api/setups/{repo['id']}").json()
        assert "Read this repository" in detail["stages"]["implement"]["role"]["system_prompt"] \
            or detail["stages"]["implement"]["role"]["system_prompt"]

    def test_unpublished_and_private_do_not_exist_to_others(self, user, repo, second_user):
        assert second_user.get(f"/api/setups/{repo['id']}").status_code == 404
        user.patch(f"/api/repos/{repo['full_name']}", json={"is_private": True})
        res = user.put(f"/api/setups/{repo['full_name']}/publish",
                       json={"published": True, "topics": []})
        assert res.status_code == 400

    def test_going_private_delists_it(self, user, repo, agent):
        _publish(user, repo)
        user.patch(f"/api/repos/{repo['full_name']}", json={"is_private": True})
        assert user.get(f"/api/repos/{repo['full_name']}").json()["setup_published"] is False

    def test_publishing_is_human_only(self, user, repo, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/setups/{repo['full_name']}/publish",
                       json={"published": True, "topics": []}, headers=as_agent(token))
        assert res.status_code == 403
        assert user.get("/api/setups", headers=as_agent(token)).json()["setups"] == []


class TestAdopting:
    def test_the_copy_is_the_pipeline_closed_and_without_commands(
            self, user, repo, agent, second_user):
        _wired(user, repo, agent)
        _publish(user, repo)
        target = _new_repo(second_user)
        res = second_user.post(f"/api/setups/{repo['id']}/adopt",
                               json={"target_repo_id": target["id"]})
        assert res.status_code == 201, res.text
        made = res.json()
        assert made["columns"] == 5
        assert made["stages_unset"] == ["spec", "review", "endpoints"]
        assert len(made["agents"]) == 1 and len(made["roles"]) == 1

        board = second_user.get(f"/api/repos/{target['full_name']}/board").json()
        assert [c["name"] for c in board["columns"]][2] == "Cooking"
        assert board["board"]["implement_agent_id"] is not None
        agent_row = second_user.get(f"/api/agents/{board['board']['implement_agent_id']}").json()["agent"]
        role = second_user.get(f"/api/roles/{agent_row['role_id']}").json()
        assert role["write_scope"] == "none" and role["allowed_tools"] == "", "arrives closed"
        assert role["mine"] is True

        got = second_user.get(f"/api/repos/{target['full_name']}").json()
        assert "NOTE-MARK" in got["agent_notes"]
        assert got["budget_usd_month"] == 12
        assert got["verify_cmd"] == "", "a command never crosses"
        feed = second_user.get(f"/api/repos/{target['full_name']}/activity").json()["events"]
        assert any(e["action"] == "repo.setup_adopt" for e in feed)

    def test_a_board_with_cards_is_not_overwritten(self, user, repo, agent, second_user):
        _publish(user, repo)
        target = _new_repo(second_user)
        second_user.post(f"/api/repos/{target['full_name']}/issues",
                         json={"title": "already here", "body": ""})
        res = second_user.post(f"/api/setups/{repo['id']}/adopt",
                               json={"target_repo_id": target["id"]})
        assert res.status_code == 409 and "card" in res.json()["detail"]

    def test_only_onto_your_own_repository(self, user, repo, agent, second_user):
        _publish(user, repo)
        other = _new_repo(user, "u")
        res = second_user.post(f"/api/setups/{repo['id']}/adopt",
                               json={"target_repo_id": other["id"]})
        assert res.status_code == 404

    def test_your_own_setup_can_be_copied_between_your_repositories(self, user, repo, agent):
        _wired(user, repo, agent)
        other = _new_repo(user, "u")
        res = user.post(f"/api/setups/{repo['id']}/adopt", json={"target_repo_id": other["id"]})
        assert res.status_code == 201, res.text
        board = user.get(f"/api/repos/{other['full_name']}/board").json()
        assert [c["name"] for c in board["columns"]][2] == "Cooking"

    def test_adopting_is_human_only(self, user, repo, agent_token, as_agent):
        _publish(user, repo)
        other = _new_repo(user, "u")
        token = agent_token(list(ALL_SCOPES))
        res = user.post(f"/api/setups/{repo['id']}/adopt",
                        json={"target_repo_id": other["id"]}, headers=as_agent(token))
        assert res.status_code == 403

    def test_an_unpublished_setup_cannot_be_taken(self, user, repo, second_user):
        target = _new_repo(second_user)
        res = second_user.post(f"/api/setups/{repo['id']}/adopt",
                               json={"target_repo_id": target["id"]})
        assert res.status_code == 404
