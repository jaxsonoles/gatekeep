"""Attacks that once worked. Each test is the request somebody would send."""
from __future__ import annotations

import threading
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from conftest import PIN
from gatekeep import config, gitcmd, main, pin as pinlib, worker
from gatekeep.auth import Actor
from gatekeep.db import cursor


def api(repo: dict, path: str = "") -> str:
    return f"/api/repos/{repo['full_name']}{path}"


def private(client, name: str) -> dict:
    res = client.post("/api/repos", json={
        "name": name, "initialize": True, "is_private": True})
    assert res.status_code == 201, res.text
    return res.json()


def bare(repo: dict):
    return gitcmd.repo_path(*repo["full_name"].split("/"))


class TestTheBuiltPageServesOnlyItself:
    """The SPA catch-all answers before anybody signs in."""

    @pytest.fixture()
    def dist(self, tmp_path, monkeypatch):
        root = tmp_path / "dist"
        root.mkdir()
        (root / "favicon.svg").write_text("<svg/>")
        (tmp_path / "secrets.key").write_text("outside")
        monkeypatch.setattr(main, "FRONTEND_DIST", root)
        return root

    def test_a_built_file_is_served(self, dist):
        assert main.dist_file("favicon.svg") == (dist / "favicon.svg").resolve()

    def test_a_path_out_of_the_build_is_not(self, dist):
        assert main.dist_file("../secrets.key") is None
        # `GET //etc/passwd` arrives as an absolute path, which replaces the root.
        assert main.dist_file((dist.parent / "secrets.key").as_posix()) is None

    def test_a_page_route_is_not_a_file(self, dist):
        assert main.dist_file("") is None
        assert main.dist_file("local/repo") is None


class TestARefIsNeverAGitOption:
    @pytest.mark.parametrize("path", [
        "/commits?ref={}", "/tree?ref={}", "/tree-meta?ref={}", "/blob?path=README.md&ref={}",
        "/raw?path=README.md&ref={}", "/readme?ref={}", "/commits/{}",
        "/compare?base={}&head=main"])
    def test_a_read_cannot_write_a_file(self, user, repo, tmp_path, path):
        target = tmp_path / "planted"
        # /commits/{sha} is one path segment, so that one can only be relative
        # to wherever gatekeep runs.
        name = "planted-by-ref" if path == "/commits/{}" else target.as_posix()
        user.get(api(repo, path.format(quote(f"--output={name}", safe=""))))
        assert list(tmp_path.iterdir()) == []
        leaked = [p for p in (config.Path.cwd() / "planted-by-ref",) if p.exists()]
        for p in leaked:
            p.unlink()
        assert not leaked

    def test_an_option_is_refused_by_name(self, user, repo):
        res = user.get(api(repo, "/commits?ref=--all"))
        assert res.status_code == 404
        assert "invalid ref" in res.text

    def test_a_default_branch_is_a_ref(self, user, repo):
        res = user.patch(api(repo), json={"default_branch": "--output=x"})
        assert res.status_code == 422
        assert user.get(api(repo)).json()["default_branch"] == "main"


class TestARunNeverWritesTheDefaultBranch:
    """Rule 6, from the side of whoever names the branch."""

    def test_a_dispatch_onto_it_is_refused(self, user, repo, agent, agent_token, as_agent):
        h = as_agent(agent_token(["board:write", "runs:write"]))
        card = user.post(api(repo, "/board/cards"), json={"title": "x"}, headers=h).json()
        res = user.post(api(repo, f"/board/cards/{card['number']}/dispatch"), headers=h,
                        json={"agent_id": agent["id"], "branch": "main"})
        assert res.status_code == 400
        assert "default branch" in res.text

    def test_a_card_pointed_at_it_is_refused_too(self, user, repo, agent, agent_token, as_agent):
        h = as_agent(agent_token(["board:write", "runs:write"]))
        card = user.post(api(repo, "/board/cards"), json={"title": "x"}, headers=h).json()
        user.patch(api(repo, f"/board/cards/{card['number']}"), json={"branch": "main"}, headers=h)
        res = user.post(api(repo, f"/board/cards/{card['number']}/dispatch"), headers=h,
                        json={"agent_id": agent["id"]})
        assert res.status_code == 400

    def test_a_run_opened_on_it_is_refused(self, user, repo, agent, agent_token, as_agent):
        res = user.post("/api/runs", headers=as_agent(agent_token(["runs:write"])), json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x", "branch": "main"})
        assert res.status_code == 400

    def test_the_worker_refuses_one_that_is_already_queued(self, user, repo, agent, monkeypatch):
        """The branch can become the default one after the run was opened."""
        monkeypatch.setattr(worker, "run_cli", lambda *a, **k: pytest.fail("the agent ran"))
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x", "branch": "work"}).json()
        before = gitcmd.resolve(bare(repo), "main")
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET branch='main' WHERE id=?", (run["id"],))
            row = conn.execute("SELECT * FROM agent_runs WHERE id=?", (run["id"],)).fetchone()
        worker._execute(row)
        done = user.get(f"/api/runs/{run['id']}").json()["run"]
        assert done["status"] == "failed"
        assert "default branch" in done["summary"]
        assert gitcmd.resolve(bare(repo), "main") == before


class TestACardLinksOnlyItsOwnRepositorysIssue:
    @pytest.fixture()
    def theirs(self, second_user):
        """An issue in somebody else's private repository."""
        repo = private(second_user, "secret-plans")
        res = second_user.post(api(repo, "/issues"), json={
            "title": "acquisition", "body": "the codeword is walrus"})
        assert res.status_code == 201, res.text
        with cursor() as conn:
            return conn.execute("SELECT id FROM issues WHERE repo_id=?",
                                (repo["id"],)).fetchone()["id"]

    def test_a_new_card_cannot_take_it(self, user, repo, theirs):
        res = user.post(api(repo, "/board/cards"), json={"title": "x", "issue_id": theirs})
        assert res.status_code == 400

    def test_an_edited_card_cannot_take_it(self, user, repo, agent, theirs):
        card = user.post(api(repo, "/board/cards"), json={"title": "x"}).json()
        url = api(repo, f"/board/cards/{card['number']}")
        assert user.patch(url, json={"issue_id": theirs}).status_code == 400
        res = user.post(f"{url}/dispatch", json={"agent_id": agent["id"]})
        assert "walrus" not in res.json()["run"]["task"]

    def test_its_own_still_links_and_unlinks(self, user, repo):
        user.post(api(repo, "/issues"), json={"title": "ours"})
        with cursor() as conn:
            ours = conn.execute("SELECT id FROM issues WHERE repo_id=?",
                                (repo["id"],)).fetchone()["id"]
        card = user.post(api(repo, "/board/cards"), json={"title": "x", "issue_id": ours})
        assert card.status_code == 201
        url = api(repo, f"/board/cards/{card.json()['number']}")
        assert user.patch(url, json={"issue_id": 0}).json()["issue_id"] is None


class TestARawFileRunsNothing:
    """/raw is gatekeep's own origin, so a script in a stranger's SVG would
    act as whoever opened it."""

    def _raw(self, user, repo, name, content):
        gd = bare(repo)
        gitcmd.commit_files(gd, "main", {name: content}, "x", "x@x", "add",
                            gitcmd.resolve(gd, "main"))
        return user.get(api(repo, f"/raw?path={name}"))

    @pytest.mark.parametrize("name", ["logo.svg", "page.xhtml"])
    def test_a_document_with_script_is_sandboxed(self, user, repo, name):
        res = self._raw(user, repo, name, "<svg xmlns='http://www.w3.org/2000/svg'/>")
        assert res.status_code == 200
        policy = res.headers["content-security-policy"]
        assert "default-src 'none'" in policy and "sandbox" in policy
        assert res.headers["x-content-type-options"] == "nosniff"

    def test_html_is_still_text(self, user, repo):
        res = self._raw(user, repo, "a.html", "<script>1</script>")
        assert res.headers["content-type"].startswith("text/plain")

    def test_a_pdf_still_opens_in_the_browsers_viewer(self, user, repo):
        """A sandboxed document may not use the PDF viewer."""
        res = self._raw(user, repo, "a.pdf", "%PDF-1.4")
        assert "sandbox" not in res.headers.get("content-security-policy", "")


class TestAPinnedTokenSeesOneRepository:
    @pytest.fixture()
    def other(self, user):
        import uuid
        return private(user, f"other{uuid.uuid4().hex[:6]}")

    @pytest.fixture()
    def pinned(self, repo, agent_token, as_agent):
        return as_agent(agent_token(["repo:read", "runs:write"], repo["id"]))

    @pytest.fixture()
    def run(self, user, agent, other):
        return user.post("/api/runs", json={"agent_id": agent["id"], "repo_id": other["id"],
                                            "task": "the other repo's task"}).json()

    def test_the_repo_list(self, user, repo, other, pinned):
        names = {r["full_name"] for r in user.get("/api/repos", headers=pinned).json()["repos"]}
        assert names == {repo["full_name"]}

    def test_runs(self, user, agent, run, pinned):
        assert user.get("/api/runs", headers=pinned).json()["runs"] == []
        assert user.get(f"/api/agents/{agent['id']}", headers=pinned).json()["runs"] == []
        for path in ("", "/evidence"):
            assert user.get(f"/api/runs/{run['id']}{path}", headers=pinned).status_code == 404
        assert user.post(f"/api/runs/{run['id']}/status", headers=pinned,
                         json={"status": "cancelled"}).status_code == 404

    def test_the_audit_feed(self, user, repo, other, pinned):
        seen = {e["repo_id"] for e in user.get("/api/audit", headers=pinned).json()["events"]}
        assert seen <= {repo["id"]}

    def test_automations(self, user, agent, other, pinned):
        made = user.post("/api/automations", json={
            "name": "nightly", "task": "look at the other repo", "repo_id": other["id"],
            "agent_id": agent["id"]})
        assert made.status_code == 201, made.text
        assert user.get("/api/automations", headers=pinned).json()["automations"] == []
        res = user.get(f"/api/automations/{made.json()['id']}", headers=pinned)
        assert res.status_code == 404

    def test_an_unpinned_token_still_sees_them(self, user, run, agent_token, as_agent):
        h = as_agent(agent_token(["repo:read"]))
        assert user.get(f"/api/runs/{run['id']}", headers=h).status_code == 200


class TestReportingOnARunNeedsTheScope:
    def test_a_read_token_cannot(self, user, repo, agent, agent_token, as_agent):
        run = user.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"], "task": "x"}).json()
        h = as_agent(agent_token(["repo:read"]))
        assert user.post(f"/api/runs/{run['id']}/status", headers=h,
                         json={"status": "cancelled"}).status_code == 403
        assert user.post(f"/api/runs/{run['id']}/events", headers=h,
                         json={"message": "x"}).status_code == 403


class TestAStrangersPrivateRepositoryIsNotThere:
    """Rule 4: a 403 would say the name exists."""

    def test_a_write_is_a_404(self, user, second_user):
        hidden = private(user, "hidden-" + second_user.username)
        assert second_user.patch(api(hidden), json={"description": "x"}).status_code == 404
        assert second_user.post(api(hidden, "/board/cards"),
                                json={"title": "x"}).status_code == 404
        res = second_user.get(f"/git/{hidden['full_name']}/info/refs?service=git-receive-pack")
        assert res.status_code == 404

    def test_an_internal_one_still_says_whose_it_is(self, repo, second_user):
        assert second_user.patch(api(repo), json={"description": "x"}).status_code == 403


class TestEveryPinGuessIsCounted:
    def test_guesses_sent_together_are_counted_apart(self, user, pin, monkeypatch):
        with cursor() as conn:
            uid = conn.execute("SELECT id FROM users WHERE username='tester'").fetchone()["id"]
        actor = Actor("user", uid, "tester", uid)
        together = threading.Barrier(3)

        def slow(guess, stored):
            together.wait(timeout=10)
            return False
        monkeypatch.setattr(pinlib, "verify_password", slow)

        def guess():
            with cursor() as conn:
                with pytest.raises((pinlib.Wrong, pinlib.Locked)):
                    pinlib.check(conn, actor, "0000")
        threads = [threading.Thread(target=guess) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with cursor() as conn:
            assert pinlib.row(conn, uid)["failures"] == 3

    def test_a_right_guess_that_lands_after_the_lock_is_refused(self, user, pin, monkeypatch):
        with cursor() as conn:
            uid = conn.execute("SELECT id FROM users WHERE username='tester'").fetchone()["id"]

        def lock_meanwhile(guess, stored):
            with cursor() as other:
                other.execute("UPDATE user_pin SET locked=1 WHERE user_id=?", (uid,))
            return True
        monkeypatch.setattr(pinlib, "verify_password", lock_meanwhile)
        with cursor() as conn, pytest.raises(pinlib.Locked):
            pinlib.check(conn, Actor("user", uid, "tester", uid), PIN)


class TestAPasswordIsNotGuessedForever:
    def test_the_form_and_git_share_one_count(self, user, new_user):
        victim = new_user()
        for _ in range(config.LOGIN_MAX_FAILURES):
            assert victim.post("/api/login", json={
                "username": victim.username, "password": "wrong"}).status_code == 401
        good = {"username": victim.username, "password": "correct horse"}
        assert victim.post("/api/login", json=good).status_code == 429
        victim.cookies.clear()
        me = private(user, "t-" + victim.username)["full_name"]
        res = victim.get(f"/git/{me}/info/refs?service=git-upload-pack",
                         auth=(victim.username, "correct horse"))
        assert res.status_code == 401

    def test_a_lock_is_one_names_and_leaves_open_sessions_alone(self, user, new_user):
        """Anyone who reaches the form can trip it, so it must cost the owner
        no more than a new sign-in for the length of the window."""
        victim = new_user()
        for _ in range(config.LOGIN_MAX_FAILURES):
            TestClient(main.app).post("/api/login", json={
                "username": victim.username, "password": "wrong"})
        assert victim.get("/api/me").json()["user"]["username"] == victim.username
        assert user.post("/api/login", json={
            "username": "tester", "password": "hunter2"}).status_code == 200

    def test_signing_in_clears_the_count(self, new_user):
        me = new_user()
        for password in ("wrong", "correct horse") * config.LOGIN_MAX_FAILURES:
            res = me.post("/api/login", json={"username": me.username, "password": password})
            assert res.status_code == (401 if password == "wrong" else 200)
