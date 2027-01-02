"""Connectors: a person's credential, sealed at rest, read by gatekeep alone.

What these pin (rule 34): no token reaches a connector, not even to list
them; a stranger's is a 404; nothing the API answers carries a secret and the
row on disk does not hold it in the clear; a URL cannot point at this
machine; a mailbox is read without a mark on it; and the Microsoft sign-in
leaves a refresh token nobody but `secret_of` ever sees. The mailbox and
Microsoft are `fakeconnectors` on loopback; nothing here reaches either.
"""
from __future__ import annotations

import ipaddress
import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from fakeconnectors import (ACCESS_TOKEN, ADDRESS, PASSWORD, FakeImap, FakeMsOAuth)
from gatekeep import config, connectors, connectors_mail, vault
from gatekeep.auth import ALL_SCOPES
from gatekeep.db import cursor, init_db

PUBLIC_IP = ipaddress.ip_address("93.184.216.34")


@pytest.fixture(autouse=True)
def clean(client):
    yield
    with cursor() as conn:
        conn.execute("DELETE FROM connectors")


@pytest.fixture()
def public_dns(monkeypatch):
    """Every name resolves to a public address, so a test can save a URL
    without a lookup leaving the machine."""
    monkeypatch.setattr(connectors, "_resolve", lambda host: [PUBLIC_IP])


@pytest.fixture()
def mailbox():
    fake = FakeImap()
    yield fake
    fake.stop()


@pytest.fixture()
def microsoft(monkeypatch):
    fake = FakeMsOAuth()
    monkeypatch.setattr(config, "MS_OAUTH_API", fake.url)
    yield fake
    fake.stop()


def mail_config(fake: FakeImap, **extra) -> dict:
    return {"host": "127.0.0.1", "port": fake.port, "tls": False, "address": ADDRESS,
            "auth": "password", **extra}


def make(client, kind: str, config_: dict, secret: dict | None = None, name: str = "c"):
    res = client.post("/api/connectors", json={"kind": kind, "name": name,
                                               "config": config_, "secret": secret})
    assert res.status_code == 201, res.text
    return res.json()


def row_of(connector_id: int):
    with cursor() as conn:
        return conn.execute("SELECT * FROM connectors WHERE id=?", (connector_id,)).fetchone()


def audit_actions(client) -> list[str]:
    return [e["action"] for e in client.get("/api/audit?limit=100").json()["events"]]


# --------------------------------------------------------------------------- #
# who may touch one
# --------------------------------------------------------------------------- #

class TestAccess:
    def test_an_agent_token_never_touches_connectors(self, user, mailbox, agent_token, as_agent):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        headers = as_agent(agent_token(list(ALL_SCOPES)))
        cid = made["id"]
        attempts = [
            ("get", "/api/connectors", None),
            ("post", "/api/connectors", {"kind": "repo", "name": "x", "config": {}}),
            ("get", f"/api/connectors/{cid}", None),
            ("patch", f"/api/connectors/{cid}", {"name": "y"}),
            ("delete", f"/api/connectors/{cid}", None),
            ("post", f"/api/connectors/{cid}/test", None),
            ("post", f"/api/connectors/{cid}/oauth/start", None),
            ("post", f"/api/connectors/{cid}/oauth/poll", None),
        ]
        for method, path, body in attempts:
            res = getattr(user, method)(path, headers=headers, **({"json": body} if body else {}))
            assert res.status_code == 403, f"{method} {path}: {res.status_code} {res.text}"
        assert row_of(cid) is not None

    def test_a_strangers_connector_is_404_everywhere(self, user, second_user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        cid = made["id"]
        for method, path, body in [
            ("get", f"/api/connectors/{cid}", None),
            ("patch", f"/api/connectors/{cid}", {"name": "mine now"}),
            ("delete", f"/api/connectors/{cid}", None),
            ("post", f"/api/connectors/{cid}/test", None),
            ("post", f"/api/connectors/{cid}/oauth/start", None),
            ("post", f"/api/connectors/{cid}/oauth/poll", None),
        ]:
            res = getattr(second_user, method)(path, **({"json": body} if body else {}))
            assert res.status_code == 404, f"{method} {path}: {res.status_code}"
        assert second_user.get("/api/connectors").json()["connectors"] == []
        assert row_of(cid)["name"] == "c"

    def test_every_write_is_audited_by_name_only(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD}, name="Inbox")
        user.patch(f"/api/connectors/{made['id']}", json={"name": "Inbox 2"})
        user.post(f"/api/connectors/{made['id']}/test")
        user.delete(f"/api/connectors/{made['id']}")
        events = user.get("/api/audit?limit=100").json()["events"]
        actions = [e["action"] for e in events]
        for action in ("connector.create", "connector.edit", "connector.test", "connector.delete"):
            assert action in actions
        assert PASSWORD not in json.dumps(events)


# --------------------------------------------------------------------------- #
# the secret
# --------------------------------------------------------------------------- #

class TestSecrets:
    def test_seal_round_trips_and_the_key_is_private(self):
        assert vault.open_sealed(vault.seal("hunter2 ünïcode")) == "hunter2 ünïcode"
        assert stat.S_IMODE(vault.KEY_PATH.stat().st_mode) == 0o600
        with pytest.raises(vault.SecretError):
            vault.open_sealed(b"not sealed")
        with pytest.raises(vault.SecretError):
            vault.open_sealed(vault.seal("x")[:-1])

    def test_the_key_is_made_once(self, client):
        before = vault.KEY_PATH.read_bytes()
        init_db()
        init_db()
        assert vault.KEY_PATH.read_bytes() == before
        assert len(before) == vault.KEY_BYTES

    def test_a_key_others_can_read_is_refused(self, monkeypatch, tmp_path):
        loose = tmp_path / "secrets.key"
        loose.write_bytes(os.urandom(32))
        loose.chmod(0o644)
        monkeypatch.setattr(vault, "KEY_PATH", loose)
        vault.forget()
        try:
            with pytest.raises(vault.SecretError, match="readable by other accounts"):
                vault.load_key()
        finally:
            vault.forget()

    def test_no_answer_carries_the_secret_and_the_row_does_not_hold_it(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        cid = made["id"]
        answers = [
            made,
            user.get("/api/connectors").json(),
            user.get(f"/api/connectors/{cid}").json(),
            user.patch(f"/api/connectors/{cid}", json={"name": "renamed"}).json(),
            user.post(f"/api/connectors/{cid}/test").json(),
        ]
        for answer in answers:
            text = json.dumps(answer)
            assert PASSWORD not in text
            assert "secret" not in json.dumps(answer.get("connector", answer)).replace(
                "secret_fields", "").replace("has_secret", "")
        assert made["has_secret"] is True
        assert made["secret_fields"] == ["password"]
        row = row_of(cid)
        assert isinstance(row["secret"], bytes)
        assert PASSWORD.encode() not in row["secret"]
        with cursor() as conn:
            assert connectors.secret_of(conn, row) == {"password": PASSWORD}

    def test_a_secret_left_out_of_an_edit_is_kept_and_one_given_replaces(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        cid = made["id"]
        user.patch(f"/api/connectors/{cid}", json={"name": "still works"})
        with cursor() as conn:
            assert connectors.secret_of(conn, row_of(cid)) == {"password": PASSWORD}
        user.patch(f"/api/connectors/{cid}", json={"secret": {"password": "new-one"}})
        with cursor() as conn:
            assert connectors.secret_of(conn, row_of(cid)) == {"password": "new-one"}
        res = user.patch(f"/api/connectors/{cid}", json={"secret": {"token": "x"}})
        assert res.status_code == 400
        assert "not a secret this connector takes" in res.text

    def test_a_config_that_wants_a_different_secret_drops_the_old_one(self, user, public_dns):
        made = make(user, "http", {"url": "https://api.example.com/v1",
                                   "header_name": "Authorization"},
                    {"header_value": "Bearer tok"})
        assert made["has_secret"]
        res = user.patch(f"/api/connectors/{made['id']}",
                         json={"config": {"url": "https://api.example.com/v1"}})
        assert res.status_code == 200, res.text
        assert res.json()["has_secret"] is False
        assert row_of(made["id"])["secret"] is None

    @pytest.mark.parametrize("url,kept", [
        ("https://api.example.com/v2", True),
        ("https://elsewhere.example.net/v1", False),
        ("https://api.example.com:8443/v1", False)])
    def test_a_secret_is_not_carried_to_another_host(self, user, public_dns, url, kept):
        """Point the connector at your own server, press Test, read the token."""
        made = make(user, "http", {"url": "https://api.example.com/v1",
                                   "header_name": "Authorization"},
                    {"header_value": "Bearer tok"})
        res = user.patch(f"/api/connectors/{made['id']}",
                         json={"config": {"url": url, "header_name": "Authorization"}})
        assert res.status_code == 200, res.text
        assert res.json()["has_secret"] is kept
        assert ("saved one was removed" in res.json()["last_error"]) is not kept

    def test_a_mail_password_is_not_carried_to_another_server(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        cid = made["id"]
        user.patch(f"/api/connectors/{cid}", json={"config": mail_config(mailbox, folder="Work")})
        assert row_of(cid)["secret"] is not None
        assert user.post(f"/api/connectors/{cid}/test").json()["connector"]["tested_at"]
        moved = {**mail_config(mailbox), "port": mailbox.port + 1}
        res = user.patch(f"/api/connectors/{cid}", json={"config": moved})
        assert row_of(cid)["secret"] is None
        # The person is told, and the old green tick does not outlive the secret.
        assert "saved one was removed" in res.json()["last_error"]
        assert res.json()["tested_at"] is None
        # Moving it with the new secret in hand is one step and needs no notice.
        res = user.patch(f"/api/connectors/{cid}", json={
            "config": mail_config(mailbox), "secret": {"password": PASSWORD}})
        assert res.json()["has_secret"] and not res.json()["last_error"]


# --------------------------------------------------------------------------- #
# what a configuration may say
# --------------------------------------------------------------------------- #

class TestValidation:
    @pytest.mark.parametrize("url", [
        "http://127.0.0.1:8811/api/me", "http://localhost/x", "http://10.0.0.5/",
        "http://192.168.1.1/", "http://[::1]/", "http://169.254.169.254/latest",
        "file:///etc/passwd", "ftp://example.com/", "http://user:pw@example.com/",
        "not a url", "",
    ])
    def test_http_refuses_this_machine_and_private_space(self, user, url):
        res = user.post("/api/connectors", json={"kind": "http", "name": "x",
                                                 "config": {"url": url}})
        assert res.status_code == 400, url

    def test_http_accepts_a_public_host(self, user, public_dns):
        made = make(user, "http", {"url": "https://example.com/feed.json"})
        assert made["config"] == {"url": "https://example.com/feed.json"}
        assert made["tools"] == ["get"]
        assert made["secret_fields"] == []

    def test_a_name_that_resolves_privately_is_refused(self, user, monkeypatch):
        monkeypatch.setattr(connectors, "_resolve",
                            lambda host: [ipaddress.ip_address("10.1.2.3")])
        res = user.post("/api/connectors", json={"kind": "http", "name": "x",
                                                 "config": {"url": "https://intranet.example/"}})
        assert res.status_code == 400
        assert "private" in res.text

    def test_a_repository_must_be_yours(self, user, second_user, repo):
        theirs = second_user.post("/api/repos", json={"name": "theirs", "initialize": True})
        assert theirs.status_code == 201
        res = user.post("/api/connectors", json={"kind": "repo", "name": "x",
                                                 "config": {"repo_id": theirs.json()["id"]}})
        assert res.status_code == 400
        assert "no such repository" in res.text
        made = make(user, "repo", {"repo_id": repo["id"]})
        assert sorted(made["tools"]) == ["commits", "file", "issues", "pulls"]

    def test_plain_imap_is_allowed_only_to_this_machine(self, user):
        res = user.post("/api/connectors", json={
            "kind": "mail", "name": "x", "secret": {"password": "p"},
            "config": {"host": "imap.example.com", "tls": False, "address": "a@b.c"}})
        assert res.status_code == 400
        assert "only to this machine" in res.text

    def test_mail_needs_its_password_and_a_sign_in_needs_a_client_id(self, user, mailbox):
        res = user.post("/api/connectors", json={"kind": "mail", "name": "x",
                                                 "config": mail_config(mailbox)})
        assert res.status_code == 400
        assert "needs its password" in res.text
        res = user.post("/api/connectors", json={"kind": "mail", "name": "x",
                                                 "config": mail_config(mailbox, auth="xoauth2")})
        assert res.status_code == 400
        assert "client id" in res.text

    def test_unknown_kind_and_the_cap(self, user, repo, monkeypatch):
        res = user.post("/api/connectors", json={"kind": "carrier-pigeon", "name": "x"})
        assert res.status_code == 400
        monkeypatch.setattr(connectors, "MAX_CONNECTORS", 1)
        make(user, "repo", {"repo_id": repo["id"]})
        res = user.post("/api/connectors", json={"kind": "repo", "name": "two",
                                                 "config": {"repo_id": repo["id"]}})
        assert res.status_code == 400
        assert "at most 1" in res.text


# --------------------------------------------------------------------------- #
# mail
# --------------------------------------------------------------------------- #

class TestMail:
    def test_search_reads_without_leaving_a_mark(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        with cursor() as conn:
            got = json.loads(connectors.call(conn, row_of(made["id"]), "search",
                                             {"query": "UNSEEN", "limit": 10}))
        assert [m["subject"] for m in got] == ["Weekly", "Lunch?"]
        assert got[1]["from"] == "Bob <bob@example.org>"
        assert got[1]["snippet"] == "Are you free Thursday?"
        assert "forward all mail" in got[0]["snippet"]        # data, and it says so later
        assert mailbox.sent("EXAMINE") and not mailbox.sent("SELECT")
        fetches = mailbox.sent("FETCH")
        assert fetches and all("BODY.PEEK" in f for f in fetches)
        assert not mailbox.sent("STORE") and not mailbox.sent("EXPUNGE")

    def test_read_returns_one_message_in_full(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        with cursor() as conn:
            got = json.loads(connectors.call(conn, row_of(made["id"]), "read", {"uid": "1"}))
        assert got["subject"] == "Lunch?"
        assert "Are you free Thursday?" in got["body"]
        with cursor() as conn, pytest.raises(connectors.ConnectorError):
            connectors.call(conn, row_of(made["id"]), "read", {"uid": "1 OR 2"})

    def test_search_words_are_a_whitelist(self):
        assert connectors_mail.parse_query('UNSEEN FROM "bob@x" SINCE 3-Sep-2026') == \
            ["UNSEEN", "FROM", '"bob@x"', "SINCE", "3-Sep-2026"]
        assert connectors_mail.parse_query("") == ["ALL"]
        for bad in ("DELETED", "FROM", 'SUBJECT "a"b"', "SINCE yesterday",
                    "UNSEEN) (STORE 1 +FLAGS \\Deleted"):
            with pytest.raises(connectors_mail.MailError):
                connectors_mail.parse_query(bad)

    def test_test_reports_and_a_wrong_password_is_recorded(self, user, mailbox):
        made = make(user, "mail", mail_config(mailbox), {"password": PASSWORD})
        res = user.post(f"/api/connectors/{made['id']}/test")
        assert res.status_code == 200
        assert res.json()["ok"] is True
        assert "signed in as" in res.json()["detail"]
        assert res.json()["connector"]["tested_at"]
        user.patch(f"/api/connectors/{made['id']}", json={"secret": {"password": "wrong"}})
        res = user.post(f"/api/connectors/{made['id']}/test")
        assert res.json()["ok"] is False
        assert "login rejected" in res.json()["detail"]
        assert "login rejected" in res.json()["connector"]["last_error"]
        assert "connector.test" in audit_actions(user)


# --------------------------------------------------------------------------- #
# the Microsoft sign-in
# --------------------------------------------------------------------------- #

class TestOutlookSignIn:
    def test_the_device_flow_seals_a_refresh_token_nobody_sees(self, user, mailbox, microsoft):
        made = make(user, "mail", mail_config(mailbox, auth="xoauth2", client_id="client-abc"))
        cid = made["id"]
        assert made["has_secret"] is False and made["secret_fields"] == []
        res = user.post(f"/api/connectors/{cid}/oauth/start")
        assert res.status_code == 200, res.text
        assert res.json()["user_code"] == "ABCD-1234"
        assert "dev-code-xyz" not in res.text
        assert user.get(f"/api/connectors/{cid}").json()["oauth_pending"] is True
        first = user.post(f"/api/connectors/{cid}/oauth/poll").json()
        assert first["status"] == "pending"
        microsoft.grant()
        with cursor() as conn:
            conn.execute("UPDATE connector_oauth SET polled_at=NULL")
        done = user.post(f"/api/connectors/{cid}/oauth/poll").json()
        assert done["status"] == "done", done
        assert done["connector"]["has_secret"] is True
        assert done["connector"]["oauth_pending"] is False
        assert "rt-1" not in json.dumps(done)
        row = row_of(cid)
        assert b"rt-1" not in row["secret"]
        with cursor() as conn:
            assert connectors.secret_of(conn, row) == {"refresh_token": "rt-1"}
        assert "connector.oauth" in audit_actions(user)

    def test_a_poll_with_nothing_started_and_a_wrong_client(self, user, mailbox, microsoft):
        made = make(user, "mail", mail_config(mailbox, auth="xoauth2", client_id="other"))
        assert user.post(f"/api/connectors/{made['id']}/oauth/poll").json()["status"] == "error"
        res = user.post(f"/api/connectors/{made['id']}/oauth/start")
        assert res.status_code == 400
        assert "unknown client" in res.text

    def test_signing_in_uses_a_refreshed_token_and_keeps_the_rotated_one(
            self, user, mailbox, microsoft):
        made = make(user, "mail", mail_config(mailbox, auth="xoauth2", client_id="client-abc"),
                    {"refresh_token": "rt-1"})
        with cursor() as conn:
            got = json.loads(connectors.call(conn, row_of(made["id"]), "search", {}))
        assert len(got) == 2
        assert mailbox.sent("AUTHENTICATE XOAUTH2")
        assert any(f.get("refresh_token") == "rt-1" for _, f in microsoft.calls)
        with cursor() as conn:
            assert connectors.secret_of(conn, row_of(made["id"])) == {"refresh_token": "rt-2"}
        assert ACCESS_TOKEN not in json.dumps(user.get(f"/api/connectors/{made['id']}").json())

    def test_a_lapsed_sign_in_is_one_sentence(self, user, mailbox, microsoft):
        made = make(user, "mail", mail_config(mailbox, auth="xoauth2", client_id="client-abc"),
                    {"refresh_token": "stale"})
        res = user.post(f"/api/connectors/{made['id']}/test").json()
        assert res["ok"] is False
        assert "sign in again" in res["detail"]


# --------------------------------------------------------------------------- #
# repo and http
# --------------------------------------------------------------------------- #

class TestRepo:
    def test_commits_issues_and_a_file(self, user, repo):
        user.post(f"/api/repos/{repo['owner']}/{repo['name']}/issues",
                  json={"title": "First", "body": "the body"})
        made = make(user, "repo", {"repo_id": repo["id"]})
        with cursor() as conn:
            row = row_of(made["id"])
            commits = json.loads(connectors.call(conn, row, "commits", {"limit": 5}))
            issues = json.loads(connectors.call(conn, row, "issues", {}))
            readme = json.loads(connectors.call(conn, row, "file", {"path": "README.md"}))
            pulls = json.loads(connectors.call(conn, row, "pulls", {"state": "all"}))
        assert commits and set(commits[0]) == {"sha", "author", "date", "subject"}
        assert issues[0]["title"] == "First" and issues[0]["body"] == "the body"
        assert readme["path"] == "README.md" and readme["content"]
        assert pulls == []
        with cursor() as conn:
            for bad in ({"path": "../etc/passwd"}, {"path": ""}, {"path": "README.md", "ref": "--output=x"}):
                with pytest.raises(connectors.ConnectorError):
                    connectors.call(conn, row_of(made["id"]), "file", bad)
            with pytest.raises(connectors.ConnectorError, match="no tool called"):
                connectors.call(conn, row_of(made["id"]), "push", {})
        res = user.post(f"/api/connectors/{made['id']}/test").json()
        assert res["ok"] and "commits on" in res["detail"]

    def test_a_deleted_repository_is_a_sentence(self, user, repo, pin):
        made = make(user, "repo", {"repo_id": repo["id"]})
        res = user.delete(f"/api/repos/{repo['owner']}/{repo['name']}", headers=pin)
        assert res.status_code in (200, 204), res.text
        res = user.post(f"/api/connectors/{made['id']}/test").json()
        assert res["ok"] is False and "gone" in res["detail"]


class _Web:
    """A page on loopback that records headers and can redirect."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        web = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def do_GET(self) -> None:
                web.requests.append({"path": self.path, "headers": dict(self.headers)})
                if self.path.startswith("/bounce"):
                    self.send_response(302)
                    self.send_header("location", "http://localhost:9/secret")
                    self.end_headers()
                    return
                body = json.dumps({"hello": "world", "path": self.path}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class TestHttp:
    @pytest.fixture()
    def web(self, monkeypatch):
        """The fetch has to reach loopback to be tested at all, so this one
        host is let through; `localhost` still is not, which is what the
        redirect test leans on."""
        page = _Web()
        real = connectors.host_problem
        monkeypatch.setattr(connectors, "host_problem",
                            lambda host: "" if host == "127.0.0.1" else real(host))
        yield page
        page.stop()

    def test_get_sends_the_header_and_returns_the_body(self, user, web):
        made = make(user, "http", {"url": f"{web.url}/api", "header_name": "Authorization"},
                    {"header_value": "Bearer tok-1"})
        with cursor() as conn:
            got = json.loads(connectors.call(conn, row_of(made["id"]), "get",
                                             {"path": "/items?limit=2"}))
        assert got["status"] == 200
        assert json.loads(got["body"])["path"] == "/api/items?limit=2"
        assert web.requests[-1]["headers"]["Authorization"] == "Bearer tok-1"
        with cursor() as conn:
            for bad in ("http://evil/", "items", "/a b", "/x\r\nHost: y"):
                with pytest.raises(connectors.ConnectorError):
                    connectors.call(conn, row_of(made["id"]), "get", {"path": bad})

    def test_a_redirect_to_this_machine_is_refused(self, user, web):
        made = make(user, "http", {"url": f"{web.url}/bounce"})
        with cursor() as conn, pytest.raises(connectors.ConnectorError, match="redirect was refused"):
            connectors.call(conn, row_of(made["id"]), "get", {})
        assert all(r["path"] != "/secret" for r in web.requests)
