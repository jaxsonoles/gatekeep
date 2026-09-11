"""Server accounts: signing in as one, and spending its own Claude Code.

Nothing here touches a real account. PAM is replaced (conftest refuses the real
one outright), accounts are fakes with homes under tmp, and `sudo` is a script
that drops its own arguments and runs the rest — so the whole path a run takes
through another account is exercised, as this user, without any privilege.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gatekeep import claudecode, config, hostaccount, hostside, main, worker
from gatekeep.db import cursor
from gatekeep.hostaccount import HostAccount

CLI = r"""#!/usr/bin/env bash
case "$1" in
  --version) echo "9.9.9 (Claude Code)"; exit 0 ;;
  auth)
    case "$2" in
      status)
        if [ -f "$HOME/.signed-in" ]; then
          cat "$HOME/.signed-in"
        else
          echo '{"loggedIn": false, "authMethod": "none", "apiProvider": "firstParty"}'
          exit 1
        fi ;;
      login)
        echo "Opening browser to sign in…"
        echo "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true&state=abc"
        printf "Paste code here if prompted > "
        read -r code
        if [ "$code" = "good-code-123#abc" ]; then
          echo '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty", "email": "carol@example.com", "subscriptionType": "max"}' > "$HOME/.signed-in"
          echo "Login successful."
        else
          echo "Login failed: Request failed with status code 400"; exit 1
        fi ;;
    esac ;;
  mcp)
    echo "Checking MCP server health…"
    echo ""
    echo "claude.ai Gmail: https://gmailmcp.googleapis.com/mcp/v1 - ✔ Connected"
    echo "plugin:pm:atlassian: https://mcp.atlassian.com/v1/sse (SSE) - ! Needs authentication"
    echo "local-fs: npx -y @modelcontextprotocol/server-filesystem /tmp - ✘ Failed to connect" ;;
  -p)
    printf 'written by %s from %s\n' "$USER" "$HOME" > NOTE.md
    env | grep -c '^ANTHROPIC_' > ENVCOUNT.txt || true
    echo '{"type":"system","subtype":"init","tools":["Write"]}'
    echo '{"type":"result","num_turns":1,"total_cost_usd":0.01,"result":"Wrote NOTE.md"}' ;;
esac
"""

SIGNED_IN = json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                        "apiProvider": "firstParty", "email": "carol@example.com",
                        "subscriptionType": "max"})


def _exe(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture()
def host(tmp_path, monkeypatch):
    """A pretend server: accounts, their groups and passwords, a sudo, a CLI."""
    accounts: dict[str, HostAccount] = {}
    groups: dict[str, set[str]] = {}
    passwords: dict[str, str] = {}
    checked: list[str] = []

    def add(name, *, uid=None, other=True, group=(), password=None, signed_in=False,
            shell="/bin/bash"):
        home = tmp_path / "home" / name
        home.mkdir(parents=True)
        if uid is None:
            uid = os.getuid() + 4242 + len(accounts) if other else os.getuid()
        acct = HostAccount(name, uid, os.getgid(), str(home), shell)
        accounts[name] = acct
        groups[name] = set(group)
        passwords[name] = password or f"pw-{name}"
        if signed_in:
            (home / ".signed-in").write_text(SIGNED_IN)
        return acct

    def pam(account, password):
        checked.append(account.name)
        return passwords.get(account.name) == password

    sudo = _exe(tmp_path / "fake-sudo",
                '#!/usr/bin/env bash\n'
                '[ "$1" = "-n" ] && [ "$2" = "-u" ] && [ "$4" = "--" ] || exit 99\n'
                'shift 4\nexec "$@"\n')
    cli = _exe(tmp_path / "claude", CLI)

    monkeypatch.setattr(config, "AUTH_MODE", "system")
    monkeypatch.setattr(config, "SUDO_BIN", str(sudo))
    monkeypatch.setattr(config, "AGENT_CLI", str(cli))
    monkeypatch.setattr(hostaccount, "lookup", lambda name: accounts.get(name or ""))
    monkeypatch.setattr(hostaccount, "groups_of", lambda a: groups.get(a.name, set()))
    monkeypatch.setattr(hostaccount, "pam_check", pam)
    # Anything that runs as the account gatekeep itself is gets a home under tmp,
    # never the real one.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    claudecode.forget()
    with cursor() as conn:
        last_user = conn.execute("SELECT COALESCE(MAX(id), 0) FROM users").fetchone()[0]

    class Host:
        pass
    h = Host()
    h.add, h.accounts, h.groups, h.checked = add, accounts, groups, checked
    yield h
    claudecode.forget()
    # The database outlives the test. An account signed in here — an admin, as
    # often as not — would otherwise stop "the last admin" meaning anything to
    # every suite that runs after this one.
    with cursor() as conn:
        conn.execute("DELETE FROM users WHERE id > ?", (last_user,))
        conn.execute("UPDATE users SET os_user = NULL")


def _login(client, name, password):
    return client.post("/api/login", json={"username": name, "password": password})


def _link(username: str, os_user: str) -> None:
    with cursor() as conn:
        conn.execute("UPDATE users SET os_user = ? WHERE username = ?",
                     (os_user, username))


def _fresh_client():
    from fastapi.testclient import TestClient
    from gatekeep.main import app
    return TestClient(app)


# --------------------------------------------------------------------------- #
# signing in
# --------------------------------------------------------------------------- #

class TestSystemSignIn:
    def test_first_sign_in_makes_a_linked_account(self, client, host):
        host.add("alice", other=False, group=["sudo"])
        res = _login(client, "alice", "pw-alice")
        assert res.status_code == 200, res.text
        user = res.json()["user"]
        assert user["username"] == "alice" and user["os_user"] == "alice"
        assert user["is_admin"] is True
        assert user["must_change_password"] is False
        me = client.get("/api/me").json()
        assert me["auth"] == "system" and me["user"]["username"] == "alice"

    def test_admin_follows_the_server_groups_at_every_sign_in(self, client, host):
        host.add("dana", other=False, group=["sudo"])
        assert _login(client, "dana", "pw-dana").json()["user"]["is_admin"]
        host.groups["dana"] = set()
        assert not _login(client, "dana", "pw-dana").json()["user"]["is_admin"]

    def test_a_wrong_password_is_refused(self, client, host):
        host.add("erin", other=False)
        res = _login(client, "erin", "nope")
        assert res.status_code == 401
        assert client.get("/api/me").json()["user"] is None

    def test_repeated_failures_lock_the_name_out(self, client, host, monkeypatch):
        monkeypatch.setattr(config, "LOGIN_MAX_FAILURES", 3)
        host.add("fred", other=False)
        for _ in range(3):
            assert _login(client, "fred", "nope").status_code == 401
        # Even the right password: the lock is on the name, not the guess.
        assert _login(client, "fred", "pw-fred").status_code == 429

    def test_system_accounts_never_reach_pam(self, client, host):
        host.add("daemon1", uid=999)
        res = _login(client, "daemon1", "pw-daemon1")
        assert res.status_code == 401
        assert res.json()["detail"] == "invalid username or password"
        assert host.checked == []

    def test_an_unknown_name_looks_like_a_wrong_password(self, client, host):
        res = _login(client, "nobody-here", "whatever")
        assert res.status_code == 401
        assert res.json()["detail"] == "invalid username or password"

    def test_nologin_shell_is_refused_after_the_password(self, client, host):
        host.add("svc", other=False, shell="/usr/sbin/nologin")
        assert _login(client, "svc", "wrong").status_code == 401
        res = _login(client, "svc", "pw-svc")
        assert res.status_code == 403

    def test_allowed_group_is_enforced(self, client, host, monkeypatch):
        monkeypatch.setattr(config, "ALLOWED_GROUP", "gatekeep")
        host.add("gina", other=False)
        assert _login(client, "gina", "pw-gina").status_code == 403
        host.add("hank", other=False, group=["gatekeep"])
        assert _login(client, "hank", "pw-hank").status_code == 200

    def test_a_same_named_gatekeep_account_is_never_taken_over(self, user, host):
        """Made in password mode, perhaps for somebody else entirely."""
        with cursor() as conn:
            conn.execute("DELETE FROM users WHERE username = 'ivan'")
        config.AUTH_MODE = "password"
        try:
            res = user.post("/api/users", json={"username": "ivan",
                                                 "password": "correct horse"})
            assert res.status_code == 201, res.text
        finally:
            config.AUTH_MODE = "system"
        host.add("ivan", other=False)
        res = _login(_fresh_client(), "ivan", "pw-ivan")
        assert res.status_code == 409
        assert "python -m gatekeep link ivan ivan" in res.json()["detail"]

    def test_another_account_needs_sudo_permission(self, client, host, monkeypatch):
        host.add("judy")
        monkeypatch.setattr(config, "SUDO_BIN", "/bin/false")
        res = _login(client, "judy", "pw-judy")
        assert res.status_code == 403
        assert "not allowed to act as judy" in res.json()["detail"]
        assert host.checked == []

    def test_another_account_signs_in_through_sudo(self, client, host):
        host.add("kate")
        res = _login(client, "kate", "pw-kate")
        assert res.status_code == 200, res.text
        assert host.checked == ["kate"]

    def test_password_mode_sessions_are_not_honoured(self, user, host):
        """A cookie from before the switch was opened with a password that no
        longer decides who anybody is."""
        assert user.get("/api/me").json()["user"] is None

    def test_gatekeep_passwords_are_refused(self, user, host):
        host.add("tester", other=False, group=["sudo"])
        _link("tester", "tester")
        assert user.post("/api/password", json={
            "current_password": "hunter2", "new_password": "longer-one"}).status_code == 400
        assert user.post("/api/users", json={
            "username": "newbie", "password": "correct horse"}).status_code == 400
        me = user.get("/api/me").json()["user"]
        assert user.post(f"/api/users/{me['id']}/password",
                         json={"password": "correct horse"}).status_code == 400

    def test_git_over_http_uses_the_server_password(self, user, repo, host):
        host.add("tester", other=False, group=["sudo"])
        _link("tester", "tester")
        import base64
        url = f"/git/{repo['full_name']}.git/info/refs?service=git-upload-pack"

        def basic(pw):
            token = base64.b64encode(f"tester:{pw}".encode()).decode()
            return {"Authorization": f"Basic {token}"}
        fresh = _fresh_client()
        assert fresh.get(url, headers=basic("hunter2")).status_code == 401
        assert fresh.get(url, headers=basic("pw-tester")).status_code == 200


class TestBoot:
    def test_the_process_account_inherits_the_existing_admin(self, user, host,
                                                            monkeypatch):
        with cursor() as conn:
            conn.execute("UPDATE users SET os_user = NULL")
            admin = conn.execute(
                "SELECT id, username FROM users WHERE os_user IS NULL AND is_admin = 1 "
                "ORDER BY id LIMIT 1").fetchone()
        me = host.add("owner", other=False)
        monkeypatch.setattr(hostaccount, "process_account", lambda: me)
        main.link_process_account()
        with cursor() as conn:
            row = conn.execute("SELECT os_user FROM users WHERE id = ?",
                               (admin["id"],)).fetchone()
            sessions = conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?",
                                    (admin["id"],)).fetchone()[0]
        assert row["os_user"] == "owner"
        assert sessions == 0
        # Idempotent: a second boot links nobody else.
        main.link_process_account()
        with cursor() as conn:
            assert conn.execute("SELECT COUNT(*) FROM users WHERE os_user = 'owner'"
                                ).fetchone()[0] == 1

    def test_refuses_a_non_loopback_bind(self, client, host, monkeypatch):
        monkeypatch.setattr(config, "HOST", "0.0.0.0")
        with pytest.raises(RuntimeError, match="non-loopback"):
            main.guard_exposure()

    def test_refuses_root(self, client, host, monkeypatch):
        monkeypatch.setattr(main.os, "geteuid", lambda: 0)
        with pytest.raises(RuntimeError, match="root"):
            main.guard_exposure()


# --------------------------------------------------------------------------- #
# the account-side helper
# --------------------------------------------------------------------------- #

def _hostside(*args, input=b"", env=None, timeout=30):
    return subprocess.run([sys.executable, "-I", "-c", hostaccount.HOSTSIDE_SOURCE,
                           *args], input=input, capture_output=True, timeout=timeout,
                          env=env)


class TestHostside:
    def test_the_conversation_answers_the_password_prompt_it_was_asked(self):
        """What PAM actually receives, without PAM.

        Linux-PAM passes an array of message pointers and a pointer to where the
        reply array goes. An info line first and the password prompt second, so
        an answer written to the wrong slot — or not written at all — shows.
        """
        import ctypes
        libc = hostside._libc()
        libc.free.argtypes = [ctypes.c_void_p]
        conv = hostside._conversation(b"s3cret pass", libc)

        info = hostside._PamMessage(4, b"Last login: never")          # PAM_TEXT_INFO
        prompt = hostside._PamMessage(hostside.PAM_PROMPT_ECHO_OFF, b"Password: ")
        messages = (ctypes.POINTER(hostside._PamMessage) * 2)(
            ctypes.pointer(info), ctypes.pointer(prompt))
        reply = ctypes.POINTER(hostside._PamResponse)()

        assert conv(2, messages, ctypes.byref(reply), None) == hostside.PAM_SUCCESS
        assert bool(reply), "no reply array was handed back"
        try:
            assert reply[0].resp is None
            assert ctypes.cast(reply[1].resp, ctypes.c_char_p).value == b"s3cret pass"
            assert reply[1].resp_retcode == 0
        finally:
            for i in range(2):
                if reply[i].resp:
                    libc.free(reply[i].resp)
            libc.free(ctypes.cast(reply, ctypes.c_void_p))

    def test_pam_refuses_to_check_another_accounts_password(self):
        """Before any PAM call: the op only ever vouches for its own caller."""
        proc = _hostside("pam", "login", "definitely-not-me", input=b"x")
        assert proc.returncode == hostside.EXIT_WRONG_ACCOUNT

    def test_paths_outside_the_cache_are_refused(self, tmp_path):
        env = {**os.environ, "HOME": str(tmp_path)}
        for bad in ("/etc/passwd", str(tmp_path / "run-1"),
                    str(tmp_path / ".cache" / "gatekeep" / "../run-1"),
                    str(tmp_path / ".cache" / "gatekeep" / "notes.txt")):
            assert _hostside("cleanup", bad, env=env).returncode == hostside.EXIT_BAD_PATH
        assert _hostside("mkdir", str(tmp_path / ".cache" / "gatekeep" / "run-7"),
                         env=env).returncode == 0

    def test_closing_stdin_stops_the_whole_group(self, tmp_path):
        marker = tmp_path / "child.pid"
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", hostaccount.HOSTSIDE_SOURCE, "run",
             str(tmp_path), "60", "null", "/bin/sh", "-c",
             f"echo $$ > {marker}; sleep 60"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        for _ in range(100):
            if marker.exists() and marker.read_text().strip():
                break
            time.sleep(0.05)
        child = int(marker.read_text())
        started = time.monotonic()
        hostaccount.release(proc)
        assert proc.returncode == hostside.EXIT_STOPPED
        assert time.monotonic() - started < 10
        time.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)

    def test_the_deadline_is_enforced_account_side(self, tmp_path):
        proc = subprocess.Popen(
            [sys.executable, "-I", "-c", hostaccount.HOSTSIDE_SOURCE, "run",
             str(tmp_path), "1", "null", "/bin/sleep", "60"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert proc.wait(timeout=20) == hostside.EXIT_TIMEOUT

    def test_another_account_gets_none_of_gatekeeps_environment(self, host, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-cross")
        monkeypatch.setenv("GATEKEEP_SECRET_THING", "nope")
        other = host.add("lena")
        env = hostaccount.account_env(other)
        assert "ANTHROPIC_API_KEY" not in env and "GATEKEEP_SECRET_THING" not in env
        assert env["HOME"] == other.home and env["USER"] == "lena"
        argv, _ = hostaccount.command(other, "claude-status", "claude")
        assert argv[:5] == [config.SUDO_BIN, "-n", "-u", "lena", "--"]
        assert "/usr/bin/env" in argv and "-i" in argv
        assert not any(a.startswith("ANTHROPIC_") for a in argv)


# --------------------------------------------------------------------------- #
# claude code, per account
# --------------------------------------------------------------------------- #

def test_subscription_is_the_only_login_that_counts():
    ok = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}
    assert claudecode.subscription_problem(ok) is None
    assert "not signed in" in claudecode.subscription_problem({"loggedIn": False})
    for method in ("api_key", "console", "apiKeyHelper"):
        assert "API key" in claudecode.subscription_problem({**ok, "authMethod": method})
    assert "bedrock" in claudecode.subscription_problem({**ok, "apiProvider": "bedrock"})


class TestClaudeSetup:
    def _signed_in_as(self, host, name, **kw):
        host.add(name, **kw)
        c = _fresh_client()
        assert _login(c, name, f"pw-{name}").status_code == 200
        return c

    def test_status_reports_an_account_that_is_not_signed_in(self, client, host):
        c = self._signed_in_as(host, "mona")
        got = c.get("/api/claude").json()
        assert got["can_act"] is True
        assert got["account"]["name"] == "mona" and got["account"]["self"] is False
        assert got["status"]["installed"] is True
        assert got["status"]["version"] == "9.9.9"
        assert got["status"]["signed_in"] is False and got["status"]["ready"] is False

    def test_signing_in_relays_the_link_and_the_code(self, client, host):
        c = self._signed_in_as(host, "nina")
        started = c.post("/api/claude/login").json()
        assert started["state"] == "running"
        assert started["url"].startswith("https://claude.com/cai/oauth/authorize")

        bad = c.post("/api/claude/login/code", json={"code": "wrong-code-999"}).json()
        assert bad["state"] == "failed" and bad["status"]["ready"] is False

        c.post("/api/claude/login")
        good = c.post("/api/claude/login/code", json={"code": "good-code-123#abc"}).json()
        assert good["state"] == "done", good
        assert good["status"]["ready"] is True
        assert good["status"]["email"] == "carol@example.com"
        with cursor() as conn:
            actions = [r["action"] for r in conn.execute(
                "SELECT action FROM audit_log WHERE actor_name = 'nina'")]
        assert "claude.login_start" in actions and "claude.login" in actions

    def test_a_code_that_is_not_a_code_never_reaches_the_cli(self, client, host):
        c = self._signed_in_as(host, "olga")
        c.post("/api/claude/login")
        res = c.post("/api/claude/login/code", json={"code": "abc def; rm -rf ~"})
        assert res.status_code == 400
        c.post("/api/claude/login/cancel")

    def test_install_runs_as_the_account(self, client, host, monkeypatch):
        c = self._signed_in_as(host, "pia")
        monkeypatch.setattr(claudecode, "install_command",
                            lambda: ["/bin/sh", "-c", 'echo "installing for $USER"'])
        c.post("/api/claude/install")
        for _ in range(100):
            job = c.get("/api/claude").json()["jobs"]["install"]
            if job["state"] != "running":
                break
            time.sleep(0.05)
        assert job["state"] == "done"
        assert "installing for pia" in job["output"]

    def test_install_and_sign_in_need_system_auth(self, user):
        assert user.post("/api/claude/install").status_code == 400
        assert user.post("/api/claude/login").status_code == 400
        got = user.get("/api/claude").json()
        assert got["auth"] == "password"

    def test_an_agent_cannot_touch_it(self, agent_token, as_agent, client, host):
        config.AUTH_MODE = "password"          # minted by the fixture's session
        try:
            token = agent_token(["repo:read", "runs:write"])
        finally:
            config.AUTH_MODE = "system"
        assert client.get("/api/claude", headers=as_agent(token)).status_code == 403


# --------------------------------------------------------------------------- #
# the server agent page
# --------------------------------------------------------------------------- #

FAKE_TOKEN = "sk-ant-oat01-NEVER-LEAVES-THE-ACCOUNT"
FAKE_USAGE = {
    "five_hour": {"utilization": 28.0, "resets_at": "2026-09-12T01:10:00+00:00",
                  "locked_reason": None},
    "seven_day": {"utilization": 48.0, "resets_at": "2026-09-12T15:00:00+00:00",
                  "locked_reason": None},
    "seven_day_opus": {"utilization": 3.0, "resets_at": "2026-09-12T15:00:00+00:00"},
    "seven_day_sonnet": None,
    "limits": [{"kind": "session", "group": "session", "percent": 28, "severity": "normal",
                "resets_at": "2026-09-12T01:10:00+00:00", "scope": None, "is_active": False}],
    "extra_usage": {"is_enabled": False, "monthly_limit": None, "used_credits": None,
                    "utilization": None, "currency": None, "decimal_places": None,
                    "spend_limit_reached": False},
}
FAKE_PROFILE = {
    "account": {"uuid": "acct-uuid-secret", "display_name": "Carol", "email": "carol@example.com",
                "has_claude_max": True, "has_claude_pro": False},
    "organization": {"uuid": "org-uuid-secret", "name": "Carol's Organization",
                     "organization_type": "claude_max", "billing_type": "stripe_subscription",
                     "rate_limit_tier": "default_claude_max_5x", "subscription_status": "active",
                     "has_extra_usage_enabled": False,
                     "subscription_created_at": "2026-05-08T04:19:33Z"},
}


@pytest.fixture()
def oauth_api(monkeypatch):
    """Anthropic's usage and profile endpoints, on loopback, answering only the
    bearer the fake account holds."""
    import http.server
    import threading

    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.headers.get("Authorization") or "")
            if self.headers.get("Authorization") != f"Bearer {FAKE_TOKEN}":
                self.send_response(401); self.end_headers(); return
            body = {"/api/oauth/usage": FAKE_USAGE, "/api/oauth/profile": FAKE_PROFILE}.get(self.path)
            if body is None:
                self.send_response(404); self.end_headers(); return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    monkeypatch.setattr(config, "CLAUDE_OAUTH_API", f"http://127.0.0.1:{srv.server_port}")
    yield hits
    srv.shutdown()


def _claude_home(account: HostAccount, *, token: str | None = FAKE_TOKEN) -> Path:
    """What a used Claude Code leaves in an account's home."""
    home = Path(account.home)
    cdir = home / ".claude"
    cdir.mkdir(exist_ok=True)
    (cdir / "settings.json").write_text(json.dumps({
        "model": "claude-fable-5-1[1m]", "theme": "dark",
        "env": {"MY_SECRET_THING": "hunter2-do-not-show"},
        "permissions": {"allow": ["Bash(git status:*)"], "deny": ["Read(.env)"]},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/opt/hook.sh", "timeout": 5}]}]},
        "enabledPlugins": {"eng@shop": True, "ghost@shop": True},
        "statusLine": {"type": "command", "command": "x"},
    }))
    if token:
        (cdir / ".credentials.json").write_text(json.dumps({
            "claudeAiOauth": {"accessToken": token, "refreshToken": "rt-secret",
                              "subscriptionType": "max"}}))
    (home / ".claude.json").write_text(json.dumps({
        "installMethod": "native", "autoUpdates": False, "numStartups": 7,
        "firstStartTime": "2026-06-22T04:10:20Z",
        "oauthAccount": {"accountUuid": "must-not-appear"},
        "projects": {"/tmp/a": {}, "/tmp/b": {}}, "mcpServers": {"local-fs": {}}}))
    (cdir / "plugins").mkdir()
    (cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({
        "version": 2, "plugins": {
            "eng@shop": [{"scope": "user", "version": "2.9.0", "installedAt": "2026-08-21T04:57:36Z",
                          "lastUpdated": "2026-08-21T04:57:36Z"}],
            "off@shop": [{"scope": "user", "version": "1.0.0"}]}}))
    (cdir / "plugins" / "known_marketplaces.json").write_text(json.dumps({
        "shop": {"source": {"source": "github", "repo": "someone/shop"},
                 "lastUpdated": "2026-09-01T00:00:00Z"}}))
    (cdir / "skills" / "tidy").mkdir(parents=True)
    (cdir / "skills" / "tidy" / "SKILL.md").write_text("# tidy")
    (cdir / "skills" / "not-a-skill").mkdir()
    (cdir / "CLAUDE.md").write_text("# global memo\n")
    proj = cdir / "projects" / "-tmp-a"
    proj.mkdir(parents=True)

    def turn(sid, mid, ts, usage, model="claude-fable-5-1", cwd="/tmp/a"):
        return json.dumps({"type": "assistant", "sessionId": sid, "timestamp": ts, "cwd": cwd,
                           "gitBranch": "main", "requestId": "req_" + mid,
                           "message": {"id": mid, "model": model, "role": "assistant",
                                       "usage": usage, "content": [{"type": "text", "text": "hi"}]}})
    u1 = {"input_tokens": 10, "cache_creation_input_tokens": 100,
          "cache_read_input_tokens": 1000, "output_tokens": 50}
    u2 = {"input_tokens": 5, "cache_creation_input_tokens": 0,
          "cache_read_input_tokens": 2000, "output_tokens": 25}
    (proj / "s1.jsonl").write_text("\n".join([
        json.dumps({"type": "summary", "aiTitle": "Tidy the shed", "sessionId": "s1"}),
        json.dumps({"type": "user", "cwd": "/tmp/a", "message": {"role": "user", "content": "go"}}),
        # One reply, two content blocks: the same message id twice, counted once.
        turn("s1", "msg_1", "2026-09-11T10:00:00Z", u1),
        turn("s1", "msg_1", "2026-09-11T10:00:01Z", u1),
        turn("s1", "msg_2", "2026-09-11T10:05:00Z", u2),
        turn("s1", "msg_3", "2026-09-10T09:00:00Z", u2, model="<synthetic>"),
    ]) + "\n")
    old = proj / "ancient.jsonl"
    old.write_text(turn("old", "msg_9", "2020-01-01T00:00:00Z", u1) + "\n")
    then = time.time() - 400 * 86400
    os.utime(old, (then, then))
    return cdir


class TestServerAgent:
    def _signed_in_as(self, host, name, **kw):
        host.add(name, **kw)
        c = _fresh_client()
        assert _login(c, name, f"pw-{name}").status_code == 200
        return c

    def test_reads_everything_as_the_account_and_leaks_nothing(self, client, host, oauth_api):
        c = self._signed_in_as(host, "rita", signed_in=True)
        _claude_home(host.accounts["rita"])
        res = c.get("/api/claude/inspect")
        assert res.status_code == 200, res.text
        raw = res.text
        got = res.json()
        assert got["can_act"] is True and got["account"]["name"] == "rita"
        insp = got["inspected"]
        assert insp["ok"] is True, insp

        # The plan, from the account's own login — which the page never sees.
        assert oauth_api and all(h == f"Bearer {FAKE_TOKEN}" for h in oauth_api)
        usage = insp["usage"]
        assert usage["available"] is True
        assert usage["windows"]["five_hour"]["utilization"] == 28.0
        assert usage["windows"]["seven_day"]["resets_at"].startswith("2026-09-12T15")
        assert usage["models"] == {"opus": {"utilization": 3.0,
                                            "resets_at": "2026-09-12T15:00:00+00:00",
                                            "locked_reason": None}}
        assert usage["limits"][0]["kind"] == "session"
        assert usage["plan"]["rate_limit_tier"] == "default_claude_max_5x"
        assert usage["plan"]["has_max"] is True
        for secret in (FAKE_TOKEN, "rt-secret", "acct-uuid-secret", "org-uuid-secret",
                       "must-not-appear", "hunter2-do-not-show"):
            assert secret not in raw, secret

        # The CLI's own view, the same fields the status endpoint shows.
        st = insp["status"]
        assert st["ready"] is True and st["email"] == "carol@example.com"
        assert st["version"] == "9.9.9"
        assert "orgId" not in raw

        # Connectors, parsed from `claude mcp list`.
        mcp = {s["name"]: s for s in insp["mcp"]["servers"]}
        assert mcp["claude.ai Gmail"]["state"] == "connected"
        assert mcp["claude.ai Gmail"]["transport"] == "http"
        assert mcp["plugin:pm:atlassian"]["state"] == "needs_auth"
        assert mcp["plugin:pm:atlassian"]["transport"] == "sse"
        assert mcp["plugin:pm:atlassian"]["target"] == "https://mcp.atlassian.com/v1/sse"
        assert mcp["local-fs"]["state"] == "failed"
        assert mcp["local-fs"]["transport"] == "stdio"

        # Plugins: installed and enabled, installed and off, enabled but gone.
        plugins = {p["key"]: p for p in insp["plugins"]["plugins"]}
        assert plugins["eng@shop"]["enabled"] is True and plugins["eng@shop"]["version"] == "2.9.0"
        assert plugins["off@shop"]["enabled"] is False
        assert plugins["ghost@shop"]["enabled"] is True and plugins["ghost@shop"]["version"] == ""
        assert insp["plugins"]["marketplaces"] == [
            {"name": "shop", "source": "someone/shop", "updated_at": "2026-09-01T00:00:00Z"}]

        # Settings: env is names only.
        settings = insp["settings"]
        assert settings["model"] == "claude-fable-5-1[1m]" and settings["theme"] == "dark"
        assert settings["env_names"] == ["MY_SECRET_THING"]
        assert settings["permissions"]["allow"] == ["Bash(git status:*)"]
        assert settings["permissions"]["deny"] == ["Read(.env)"]
        assert settings["hooks"] == [{"event": "Stop", "matcher": "", "type": "command",
                                      "command": "/opt/hook.sh", "timeout": 5}]
        assert settings["status_line"] is True
        assert settings["install"]["method"] == "native"
        assert settings["install"]["startups"] == 7
        assert settings["install"]["projects"] == 2
        assert settings["install"]["user_mcp_servers"] == ["local-fs"]

        files = insp["files"]
        assert files["skills"] == ["tidy"]
        assert files["memory"]["exists"] is True and files["memory"]["bytes"] > 0

        # Sessions: deduplicated, dated, bounded by age.
        sessions = insp["sessions"]
        assert sessions["count"] == 1
        s1 = sessions["sessions"][0]
        assert s1["id"] == "s1" and s1["title"] == "Tidy the shed"
        assert s1["cwd"] == "/tmp/a" and s1["branch"] == "main"
        assert s1["messages"] == 3
        assert s1["tokens"] == {"input": 20, "cache_create": 100, "cache_read": 5000, "output": 100}
        assert sessions["total"] == s1["tokens"]
        assert [d["date"] for d in sessions["days"]] == ["2026-09-11", "2026-09-10"]
        assert sessions["days"][0]["messages"] == 2
        assert sessions["projects"][0]["cwd"] == "/tmp/a"
        assert set(sessions["models"]) == {"claude-fable-5-1"}
        assert sessions["truncated"] is False

        # What its runs have cost through gatekeep, empty here but shaped.
        assert got["spend"]["all"]["runs"] == 0 and got["spend"]["week"]["run_cost"] == 0

    def test_usage_out_of_reach_leaves_the_rest_readable(self, client, host):
        c = self._signed_in_as(host, "sara", signed_in=True)
        _claude_home(host.accounts["sara"])
        insp = c.get("/api/claude/inspect").json()["inspected"]
        assert insp["ok"] is True
        assert insp["usage"]["available"] is False
        assert insp["usage"]["error"].startswith("could not read usage")
        assert insp["usage"]["plan"] is None
        assert len(insp["mcp"]["servers"]) == 3
        assert insp["sessions"]["count"] == 1

    def test_no_login_stored_means_no_usage_and_no_request(self, client, host, oauth_api):
        c = self._signed_in_as(host, "tess")
        _claude_home(host.accounts["tess"], token=None)
        insp = c.get("/api/claude/inspect").json()["inspected"]
        assert insp["usage"]["available"] is False
        assert "no Claude subscription login" in insp["usage"]["error"]
        assert oauth_api == []

    def test_is_cached_until_asked_fresh(self, client, host, oauth_api):
        c = self._signed_in_as(host, "uma", signed_in=True)
        _claude_home(host.accounts["uma"])
        c.get("/api/claude/inspect")
        c.get("/api/claude/inspect")
        assert len(oauth_api) == 2
        c.get("/api/claude/inspect?fresh=true")
        assert len(oauth_api) == 4

    def test_runs_as_the_account_through_sudo(self, host):
        other = host.add("lena")
        argv, _ = hostaccount.command(other, "claude-inspect", "claude",
                                      config.CLAUDE_OAUTH_API, "30")
        assert argv[:5] == [config.SUDO_BIN, "-n", "-u", "lena", "--"]
        assert argv[-4:] == ["claude-inspect", "claude", config.CLAUDE_OAUTH_API, "30"]

    def test_an_agent_cannot_see_it(self, agent_token, as_agent, client, host):
        config.AUTH_MODE = "password"
        try:
            token = agent_token(["repo:read", "runs:write"])
        finally:
            config.AUTH_MODE = "system"
        assert client.get("/api/claude/inspect", headers=as_agent(token)).status_code == 403

    def test_counts_what_this_persons_runs_spent(self, user, repo, agent):
        with cursor() as conn:
            conn.execute("""INSERT INTO agent_runs (agent_id, repo_id, task, status, created_at,
                            cost_usd, input_tokens, output_tokens)
                            VALUES (?, ?, 'x', 'succeeded', strftime('%Y-%m-%dT%H:%M:%SZ','now'),
                                    0.25, 100, 40)""", (agent["id"], repo["id"]))
            conn.execute("""INSERT INTO agent_runs (agent_id, repo_id, task, status, created_at,
                            cost_usd, input_tokens, output_tokens)
                            VALUES (?, ?, 'y', 'failed', '2020-01-01T00:00:00Z', 0.5, 10, 4)""",
                         (agent["id"], repo["id"]))
            conn.execute("""INSERT INTO agent_runs (agent_id, repo_id, task, status, created_at)
                            VALUES (?, ?, 'z', 'queued', strftime('%Y-%m-%dT%H:%M:%SZ','now'))""",
                         (agent["id"], repo["id"]))
        spend = user.get("/api/claude/inspect").json()["spend"]
        assert spend["week"]["runs"] == 2 and spend["week"]["run_cost"] == 0.25
        assert spend["week"]["succeeded"] == 1 and spend["week"]["failed"] == 0
        assert spend["all"]["runs"] == 3 and spend["all"]["run_cost"] == 0.75
        assert spend["all"]["failed"] == 1
        assert spend["all"]["input_tokens"] == 110


# --------------------------------------------------------------------------- #
# runs and answers, as the account
# --------------------------------------------------------------------------- #

@pytest.fixture()
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")


def _queued_run(user, repo, agent):
    """Dispatched under password auth, while the fixture session still counts;
    the run is executed after the switch, which is what is under test."""
    config.AUTH_MODE = "password"
    try:
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "Leave a note"}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
    finally:
        config.AUTH_MODE = "system"
    return out["run"]


def _git_dir(repo):
    return config.REPOS_DIR / repo["owner"] / f"{repo['name']}.git"


class TestRunsAsTheAccount:
    def _setup(self, user, repo, agent, host, **kw):
        acct = host.add("quinn", **kw)
        run = _queued_run(user, repo, agent)
        _link("tester", "quinn")
        return acct, run

    def test_a_run_spends_its_owners_claude_code_in_its_owners_home(
            self, user, repo, agent, host, quiet_queue, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-cross")
        acct, run = self._setup(user, repo, agent, host, signed_in=True)
        before = subprocess.run(["git", "--git-dir", str(_git_dir(repo)), "rev-parse",
                                 repo["default_branch"]], capture_output=True,
                                text=True, check=True).stdout.strip()
        worker.execute(worker.claim_next())

        with cursor() as conn:
            got = conn.execute("SELECT status, summary FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
            events = [r["message"] for r in conn.execute(
                "SELECT message FROM run_events WHERE run_id=?", (run["id"],))]
        assert got["status"] == "succeeded", (got["summary"], events)
        assert any("(as quinn)" in e for e in events)

        note = subprocess.run(["git", "--git-dir", str(_git_dir(repo)), "show",
                               f"{run['branch']}:NOTE.md"], capture_output=True,
                              text=True, check=True).stdout
        assert note.strip() == f"written by quinn from {acct.home}"
        count = subprocess.run(["git", "--git-dir", str(_git_dir(repo)), "show",
                                f"{run['branch']}:ENVCOUNT.txt"], capture_output=True,
                               text=True, check=True).stdout
        assert count.strip() == "0"

        after = subprocess.run(["git", "--git-dir", str(_git_dir(repo)), "rev-parse",
                                repo["default_branch"]], capture_output=True,
                               text=True, check=True).stdout.strip()
        assert before == after
        # Nothing left behind in the account's home, or in gatekeep's.
        assert list((Path(acct.home) / ".cache" / "gatekeep").iterdir()) == []
        assert not (config.WORK_DIR / f"run-{run['id']}").exists()

    def test_the_verify_command_runs_as_the_account_too(
            self, user, repo, agent, host, quiet_queue):
        acct, run = self._setup(user, repo, agent, host, signed_in=True)
        res = user.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                       json={"verify_cmd": 'test "$USER" = quinn && test -f NOTE.md'})
        assert res.status_code == 200, res.text
        worker.execute(worker.claim_next())
        with cursor() as conn:
            got = conn.execute("SELECT status, verify_status FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
        assert (got["status"], got["verify_status"]) == ("succeeded", "passed")

    def test_a_run_whose_owner_is_not_signed_in_says_so(
            self, user, repo, agent, host, quiet_queue):
        acct, run = self._setup(user, repo, agent, host)
        worker.execute(worker.claim_next())
        with cursor() as conn:
            got = conn.execute("SELECT status, summary FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
        assert got["status"] == "failed"
        assert "not signed in" in got["summary"] and "quinn" in got["summary"]

    def test_an_unlinked_owner_has_no_login_to_spend(
            self, user, repo, agent, host, quiet_queue):
        run = _queued_run(user, repo, agent)
        worker.execute(worker.claim_next())
        with cursor() as conn:
            got = conn.execute("SELECT status, summary FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
        assert got["status"] == "failed"
        assert "not linked to an account on this server" in got["summary"]

    def test_an_api_key_login_is_refused_before_anything_runs(
            self, user, repo, agent, host, quiet_queue):
        acct, run = self._setup(user, repo, agent, host)
        (Path(acct.home) / ".signed-in").write_text(json.dumps(
            {"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty"}))
        worker.execute(worker.claim_next())
        with cursor() as conn:
            got = conn.execute("SELECT status, summary FROM agent_runs WHERE id=?",
                               (run["id"],)).fetchone()
        assert got["status"] == "failed" and "API key" in got["summary"]


class TestAnswersAsTheAsker:
    def test_an_answer_is_produced_in_the_askers_home_and_left_nowhere(
            self, user, repo, host):
        acct = host.add("rosa", signed_in=True)
        _link("tester", "rosa")
        res = user.post(f"/api/repos/{repo['full_name']}/conversations",
                        json={"message": "What is here?"})
        assert res.status_code == 201, res.text
        number = res.json()["number"]
        for _ in range(200):
            convo = user.get(
                f"/api/repos/{repo['full_name']}/conversations/{number}").json()
            if all(m["state"] != "pending" for m in convo["messages"]):
                break
            time.sleep(0.05)
        agent_msg = convo["messages"][-1]
        assert agent_msg["state"] == "done", agent_msg
        assert agent_msg["body"] == "Wrote NOTE.md"
        assert list((Path(acct.home) / ".cache" / "gatekeep").iterdir()) == []
        # Rule 17: an answer lands nothing.
        branches = subprocess.run(["git", "--git-dir", str(_git_dir(repo)), "branch",
                                   "--list"], capture_output=True, text=True).stdout
        assert [b.strip("* ") for b in branches.splitlines()] == [repo["default_branch"]]
