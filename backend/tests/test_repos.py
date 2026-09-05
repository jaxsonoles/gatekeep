"""Repos, visibility, and the git smart-HTTP endpoints."""
import base64

import pytest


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

    def test_anonymous_gets_404_not_403(self, client, user, private_repo):
        """404 rather than 403 — a private repo should not confirm it exists."""
        user.post("/api/logout")
        res = client.get(f"/api/repos/{private_repo['full_name']}")
        assert res.status_code == 404

    def test_private_repo_is_absent_from_the_anonymous_list(
            self, client, user, private_repo):
        user.post("/api/logout")
        names = [r["name"] for r in client.get("/api/repos").json()["repos"]]
        assert private_repo["name"] not in names

    def test_token_without_repo_read_cannot_read_a_private_repo(
            self, user, private_repo, agent, as_agent):
        res = user.post(f"/api/agents/{agent['id']}/tokens",
                        json={"scopes": ["runs:write"]})
        token = res.json()["token"]
        user.post("/api/logout")
        got = user.get(f"/api/repos/{private_repo['full_name']}",
                       headers=as_agent(token))
        assert got.status_code == 403


class TestGitHttp:
    def _auth(self, username, password):
        raw = base64.b64encode(f"{username}:{password}".encode()).decode()
        return {"Authorization": f"Basic {raw}"}

    def test_public_repo_advertises_refs_anonymously(self, client, user, repo):
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-upload-pack"})
        assert res.status_code == 200
        assert res.content.startswith(b"001e# service=git-upload-pack")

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
        token = user.post(f"/api/agents/{agent['id']}/tokens",
                          json={"scopes": ["repo:read", "repo:write"]}).json()["token"]
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("anything", token))
        assert res.status_code == 200

    def test_token_without_repo_write_cannot_push(self, client, user, repo, agent):
        token = user.post(f"/api/agents/{agent['id']}/tokens",
                          json={"scopes": ["repo:read"]}).json()["token"]
        user.post("/api/logout")
        res = client.get(f"/git/{repo['full_name']}/info/refs",
                         params={"service": "git-receive-pack"},
                         headers=self._auth("anything", token))
        assert res.status_code == 403

    def test_agent_writes_disabled_on_the_repo_blocks_the_push(
            self, client, user, repo, agent):
        user.patch(f"/api/repos/{repo['full_name']}", json={"agent_write": False})
        token = user.post(f"/api/agents/{agent['id']}/tokens",
                          json={"scopes": ["repo:read", "repo:write"]}).json()["token"]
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
