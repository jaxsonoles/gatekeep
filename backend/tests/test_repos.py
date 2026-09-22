"""Repos, visibility, and the git smart-HTTP endpoints."""
import base64

import pytest

from conftest import mint


class TestRepoBasics:
    def test_create_seeds_a_readme(self, user, repo):
        tree = user.get(f"/api/repos/{repo['full_name']}/tree").json()
        assert any(e["name"] == "README.md" for e in tree["entries"])

    def test_duplicate_name_is_a_conflict(self, user, repo):
        res = user.post("/api/repos", json={"name": repo["name"]})
        assert res.status_code == 409

    def test_invalid_name_is_rejected(self, user):
        for bad in ("../escape", "has space", "-leading"):
            assert user.post("/api/repos", json={"name": bad}).status_code == 422

    def test_the_template_brings_a_page_and_its_commands(self, user):
        """A repository made the way the form makes it: the dashboard template
        as its first commit, and the start and check commands that run it."""
        import uuid
        from gatekeep import apps
        name = f"t{uuid.uuid4().hex[:8]}"
        res = user.post("/api/repos", json={
            "name": name, "description": "a tool", "template": True})
        assert res.status_code == 201, res.text
        made = res.json()
        assert made["is_app"] is True
        assert made["preview_cmd"] == apps.PREVIEW_CMD
        assert made["verify_cmd"] == apps.VERIFY_CMD
        assert made["note"] == ""
        tree = user.get(f"/api/repos/{made['full_name']}/tree").json()
        names = {e["name"] for e in tree["entries"]}
        assert {"README.md", "CLAUDE.md", "app", "static", "tests"} <= names
        readme = user.get(f"/api/repos/{made['full_name']}/readme").json()["readme"]
        assert readme["content"].startswith(f"# {name}\n\na tool")

    def test_the_default_is_still_a_bare_repository(self, user, repo):
        assert repo["is_app"] is False
        assert repo["preview_cmd"] == "" and repo["verify_cmd"] == ""
        tree = user.get(f"/api/repos/{repo['full_name']}/tree").json()
        assert [e["name"] for e in tree["entries"]] == ["README.md"]

    def test_deploy_without_a_template_is_a_note_not_a_failure(self, user):
        import uuid
        from gatekeep import deploy
        from gatekeep.db import cursor
        res = user.post("/api/repos", json={
            "name": f"n{uuid.uuid4().hex[:8]}", "deploy": True})
        assert res.status_code == 201, res.text
        made = res.json()
        assert "no start command" in made["note"]
        with cursor() as conn:
            assert deploy.get(conn, made["id"]) is None

    def test_agent_cannot_create_a_repo(self, user, agent_token, as_agent):
        token = agent_token(["repo:write"])
        res = user.post("/api/repos", json={"name": "agentmadeonce"},
                        headers=as_agent(token))
        assert res.status_code == 403


class TestVisibility:
    @pytest.fixture()
    def private_repo(self, user):
        import uuid
        res = user.post("/api/repos",
                        json={"name": f"p{uuid.uuid4().hex[:8]}", "is_private": True})
        assert res.status_code == 201
        return res.json()

    def test_owner_sees_a_private_repo(self, user, private_repo):
        assert user.get(f"/api/repos/{private_repo['full_name']}").status_code == 200

    def test_a_stranger_gets_404_not_403(self, second_user, private_repo):
        """404 rather than 403 — a private repo should not confirm it exists,
        and another account on the same instance is exactly who it must not
        confirm it to (rule 4)."""
        res = second_user.get(f"/api/repos/{private_repo['full_name']}")
        assert res.status_code == 404

    def test_anonymous_gets_401_for_private_and_internal_alike(
            self, client, user, repo, private_repo):
        """With a login required there is nothing to leak: a stranger with no
        session is refused before the repo is even looked up."""
        user.post("/api/logout")
        assert client.get(f"/api/repos/{private_repo['full_name']}").status_code == 401
        assert client.get(f"/api/repos/{repo['full_name']}").status_code == 401

    def test_private_repo_is_absent_from_a_strangers_list(
            self, second_user, private_repo, repo):
        names = [r["name"] for r in second_user.get("/api/repos").json()["repos"]]
        assert private_repo["name"] not in names
        assert repo["name"] in names          # internal: every account sees it

    def test_anonymous_reads_come_back_when_login_is_optional(
            self, client, user, repo, private_repo, monkeypatch):
        from gatekeep import config
        monkeypatch.setattr(config, "REQUIRE_LOGIN", False)
        user.post("/api/logout")
        names = [r["name"] for r in client.get("/api/repos").json()["repos"]]
        assert repo["name"] in names
        assert private_repo["name"] not in names
        assert client.get(f"/api/repos/{private_repo['full_name']}").status_code == 404


    def test_token_without_repo_read_cannot_read_a_private_repo(
            self, user, private_repo, agent, as_agent):
        token = mint(user, agent["id"], ["runs:write"])["token"]
        user.post("/api/logout")
        got = user.get(f"/api/repos/{private_repo['full_name']}",
                       headers=as_agent(token))
        assert got.status_code == 403


class TestGitHttp:
    def _auth(self, username, password):
        raw = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}

    def test_anonymous_clone_is_challenged_when_login_is_required(
            self, client, user, repo):
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-upload-pack"})
        assert res.status_code == 401
        assert "Basic" in res.headers.get("www-authenticate", "")

    def test_any_account_can_clone_an_internal_repo(self, client, user, repo,
                                                    second_user):
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-upload-pack"},
                         headers=self._auth(second_user.username, "correct horse"))
        assert res.status_code == 200
        assert res.content.startswith(b"001e# service=git-upload-pack")

    def test_public_repo_advertises_refs_anonymously_when_login_is_optional(
            self, client, user, repo, monkeypatch):
        from gatekeep import config
        monkeypatch.setattr(config, "REQUIRE_LOGIN", False)
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-upload-pack"})
        assert res.status_code == 200


    def test_only_the_smart_protocol_is_served(self, client, repo):
        res = client.get(f"/git/{repo['full_name']}/info/refs")
        assert res.status_code == 400

    def test_push_without_credentials_is_challenged(self, client, user, repo):
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"})
        assert res.status_code == 401
        assert "Basic" in res.headers.get("www-authenticate", "")

    def test_password_login_authenticates_a_push(self, client, user, repo):
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("tester", "hunter2"))
        assert res.status_code == 200

    def test_agent_token_works_as_the_password(self, client, user, repo,
                                               agent, as_agent):
        token = mint(user, agent["id"], ["repo:read", "repo:write"])["token"]
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("anything", token))
        assert res.status_code == 200

    def test_token_without_repo_write_cannot_push(self, client, user, repo, agent):
        token = mint(user, agent["id"], ["repo:read"])["token"]
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("anything", token))
        assert res.status_code == 403

    def test_agent_writes_disabled_on_the_repo_blocks_the_push(
            self, client, user, repo, agent):
        user.put(f"/api/repos/{repo['full_name']}/agent-policy",
                 json={"agent_write": False})
        token = mint(user, agent["id"], ["repo:read", "repo:write"])["token"]
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("anything", token))
        assert res.status_code == 403


class TestAuditFeed:
    def test_feed_is_scoped_to_the_signed_in_owner(self, user, repo):
        """Every row belongs to this user — including rows an agent of theirs
        wrote, which carry the agent's name but the owner's id."""
        me = user.get("/api/me").json()["user"]
        events = user.get("/api/audit").json()["events"]
        assert events, "creating a repo should have written an audit entry"
        assert all(e["owner_id"] == me["id"] for e in events)
        assert any(e["action"] == "repo.create" for e in events)

    def test_agent_actions_are_attributed_to_the_agent(
            self, user, repo, agent_token, as_agent):
        token = agent_token(["board:write"])
        user.post(f"/api/repos/{repo['full_name']}/board/cards",
                  json={"title": "by an agent"}, headers=as_agent(token))
        events = user.get("/api/audit").json()["events"]
        card_events = [e for e in events if e["action"] == "card.create"]
        assert card_events and card_events[0]["actor_kind"] == "agent"


class TestInternalRepos:
    """A repo that is not private is internal: every account on this instance
    can read it and clone it, file a bug on it, and nothing more. Agents stay
    inside their owner's world regardless."""

    def test_a_stranger_can_read_but_not_write(self, second_user, repo):
        assert second_user.get(f"/api/repos/{repo['full_name']}").status_code == 200
        assert second_user.get(f"/api/repos/{repo['full_name']}/tree").status_code == 200
        assert second_user.patch(f"/api/repos/{repo['full_name']}",
                                 json={"description": "mine now"}).status_code == 403
        assert second_user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                               json={"verify_cmd": "true"}).status_code == 403
        assert second_user.delete(f"/api/repos/{repo['full_name']}").status_code == 403

    def test_a_stranger_cannot_push(self, client, user, repo, second_user):
        user.post("/api/logout")
        raw = base64.b64encode(f"{second_user.username}:correct horse".encode()).decode()
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers={"Authorization": f"Basic {raw}"})
        assert res.status_code == 403

    def test_a_stranger_can_file_an_issue_and_comment(self, user, second_user, repo):
        res = second_user.post(f"/api/repos/{repo['full_name']}/issues",
                               json={"title": "it broke", "body": "on first run"})
        assert res.status_code == 201, res.text
        n = res.json()["number"]
        assert res.json()["author"]["name"] == second_user.username
        res = second_user.post(f"/api/repos/{repo['full_name']}/issues/{n}/comments",
                               json={"body": "still broken"})
        assert res.status_code == 201
        # The owner sees it, attributed.
        got = user.get(f"/api/repos/{repo['full_name']}/issues/{n}").json()
        assert got["issue"]["author"]["name"] == second_user.username
        assert len(got["comments"]) == 1

    def test_a_stranger_cannot_land_an_issue_on_the_board(self, second_user, repo):
        res = second_user.post(f"/api/repos/{repo['full_name']}/issues",
                               json={"title": "do this", "add_to_board": True})
        assert res.status_code == 403

    def test_a_stranger_cannot_edit_or_close_an_issue(self, user, second_user, repo):
        n = user.post(f"/api/repos/{repo['full_name']}/issues",
                      json={"title": "owner's"}).json()["number"]
        res = second_user.patch(f"/api/repos/{repo['full_name']}/issues/{n}",
                                json={"state": "closed"})
        assert res.status_code == 403

    def test_a_stranger_cannot_open_a_pull(self, second_user, repo):
        res = second_user.post(f"/api/repos/{repo['full_name']}/pulls", json={
            "title": "x", "head_branch": "main", "base_branch": "main"})
        assert res.status_code == 403

    def test_another_accounts_agent_cannot_read_an_internal_repo(
            self, user, second_user, repo):
        """A token minted before a neighbour's repo existed must not have
        grown to cover it (rules 1 and 3)."""
        agent = second_user.post("/api/agents", json={"name": "theirs"}).json()
        token = mint(second_user, agent["id"], ["repo:read"], password="correct horse")["token"]
        h = {"Authorization": f"Bearer {token}"}
        assert user.get(f"/api/repos/{repo['full_name']}", headers=h).status_code == 404
        assert user.post(f"/api/repos/{repo['full_name']}/issues", headers=h,
                         json={"title": "sneaky"}).status_code == 404

    def test_the_owners_agent_still_needs_repo_read(self, user, repo, agent_token, as_agent):
        """Before this an internal repo was readable by any token at all —
        even one holding no repo:read — because the check returned early."""
        token = agent_token(["runs:write"])
        res = user.get(f"/api/repos/{repo['full_name']}", headers=as_agent(token))
        assert res.status_code == 403
        token = agent_token(["repo:read"])
        res = user.get(f"/api/repos/{repo['full_name']}", headers=as_agent(token))
        assert res.status_code == 200

    def test_another_accounts_agent_cannot_clone_an_internal_repo(
            self, client, user, second_user, repo):
        agent = second_user.post("/api/agents", json={"name": "cloner"}).json()
        token = mint(second_user, agent["id"], ["repo:read"], password="correct horse")["token"]
        user.post("/api/logout")
        raw = base64.b64encode(f"x:{token}".encode()).decode()
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-upload-pack"},
                         headers={"Authorization": f"Basic {raw}"})
        assert res.status_code == 404

    def test_an_admin_is_not_a_read_grant(self, user, second_user):
        """Admin means managing accounts and nothing else."""
        import uuid
        theirs = second_user.post("/api/repos", json={
            "name": f"s{uuid.uuid4().hex[:8]}", "is_private": True}).json()
        assert user.get(f"/api/repos/{theirs['full_name']}").status_code == 404
