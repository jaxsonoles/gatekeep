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
