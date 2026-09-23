"""Phone notifications: the instance's bot, each account's link to it, and the
two buttons. Every Telegram call in here lands on faketelegram; the real
service is a dead port for the whole suite (conftest)."""
import stat

import pytest

from gatekeep import config, notify, worker
from gatekeep.db import cursor

from conftest import PIN, PIN_HEADER
from faketelegram import (BOT_USERNAME, GOOD_TOKEN, FakeTelegram, callback,
                          private_message)


@pytest.fixture(autouse=True)
def fresh_instance(client):
    """The database outlives one test. The bot, every link, every queued
    message and the PIN are instance state, so each test starts with none of
    them — the `pin` fixture (via agent_token) sets the PIN back where a test
    needs one."""
    with cursor() as conn:
        for table in ("notify_actions", "notifications", "user_notify", "user_pin",
                      "server_settings"):
            conn.execute(f"DELETE FROM {table}")
    yield


@pytest.fixture()
def bot(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(config, "TELEGRAM_API_BASE", fake.url)
    monkeypatch.setattr(config, "NOTIFY_ENABLED", True)
    yield fake
    fake.stop()


@pytest.fixture()
def configured(user, bot):
    """The admin has pasted the bot token and a link address."""
    res = user.put("/api/server/notify",
                   json={"bot_token": GOOD_TOKEN, "base_url": "https://forge.example.ts.net/"})
    assert res.status_code == 200, res.text
    return user


def _link(client, bot, telegram_user=777):
    """Walk one account through Connect: gatekeep hands out a code, the person
    opens the bot with it, the poller sees the /start."""
    res = client.post("/api/notify/telegram/link")
    assert res.status_code == 200, res.text
    code = res.json()["url"].split("start=")[1]
    bot.push(private_message(f"/start {code}", user_id=telegram_user))
    notify.poll_once()
    state = client.get("/api/notify").json()
    assert state["linked"], state
    return state


@pytest.fixture()
def linked(configured, bot):
    _link(configured, bot)
    return configured


def _gated_run(user, repo, agent, agent_token, as_agent):
    """An agent opening a run on a guarded repo: the one event that stops
    everything until a person acts."""
    token = agent_token(["repo:read", "runs:write"])
    res = user.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                       "task": "Add dark mode toggle"},
                    headers=as_agent(token))
    assert res.status_code == 201, res.text
    assert res.json()["status"] == "awaiting_approval"
    return res.json()


def _rows(sql, *args):
    with cursor() as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _buttons(params):
    rows = (params.get("reply_markup") or {}).get("inline_keyboard") or []
    return [b["text"] for row in rows for b in row]


def _tap(bot, params, label):
    button = next(b for row in params["reply_markup"]["inline_keyboard"]
                  for b in row if b["text"] == label)
    return button["callback_data"]


class TestTheBotIsTheAdmins:
    def test_saving_the_token_asks_telegram_who_the_bot_is(self, user, bot):
        res = user.put("/api/server/notify", json={"bot_token": GOOD_TOKEN})
        assert res.status_code == 200, res.text
        assert res.json()["telegram"] == {
            "configured": True, "bot_username": BOT_USERNAME, "poll_error": "",
            "polled_at": None, "enabled": True}
        assert [m for m, _ in bot.calls] == ["getMe"]

    def test_a_token_telegram_rejects_is_not_kept(self, user, bot):
        res = user.put("/api/server/notify", json={"bot_token": "999:nope"})
        assert res.status_code == 400
        assert "Unauthorized" in res.json()["detail"]
        assert user.get("/api/server/notify").json()["telegram"]["configured"] is False

    def test_the_token_never_comes_back_out(self, configured, bot):
        for path in ("/api/server/notify", "/api/notify", "/api/audit"):
            assert GOOD_TOKEN not in configured.get(path).text
            assert "good-token" not in configured.get(path).text

    def test_a_non_admin_cannot_touch_the_bot(self, second_user, bot):
        assert second_user.get("/api/server/notify").status_code == 403
        res = second_user.put("/api/server/notify", json={"bot_token": GOOD_TOKEN})
        assert res.status_code == 403
        assert not bot.calls

    def test_the_link_address_must_be_a_web_address(self, user, bot):
        res = user.put("/api/server/notify", json={"base_url": "forge.local"})
        assert res.status_code == 400
        res = user.put("/api/server/notify", json={"base_url": "https://forge.local/"})
        assert res.json()["base_url"] == "https://forge.local"

    def test_swapping_bots_unlinks_every_phone(self, linked, bot, monkeypatch):
        monkeypatch.setattr("faketelegram.BOT_USERNAME", "other_bot")
        with cursor() as conn:
            notify.set_setting(conn, notify.SETTING_BOT, "old_bot")
        assert linked.put("/api/server/notify",
                          json={"bot_token": GOOD_TOKEN}).status_code == 200
        assert linked.get("/api/notify").json()["linked"] is False

    def test_removing_the_bot_clears_it(self, configured, bot):
        res = configured.put("/api/server/notify", json={"bot_token": ""})
        assert res.json()["telegram"]["configured"] is False
        audit = configured.get("/api/audit").json()["events"]
        assert any(e["action"] == "server.notify_set" and "removed" in e["detail"]
                   for e in audit)


class TestLinkingAPhone:
    def test_connect_is_a_one_time_code_the_bot_redeems(self, configured, bot):
        state = _link(configured, bot)
        assert state["telegram_name"] == "Jax (@jax)"
        assert "Linked to gatekeep as <b>tester</b>" in bot.last()["text"]
        audit = configured.get("/api/audit").json()["events"]
        assert any(e["action"] == "notify.link" for e in audit)

    def test_the_link_url_names_the_bot(self, configured, bot):
        url = configured.post("/api/notify/telegram/link").json()["url"]
        assert url.startswith(f"https://t.me/{BOT_USERNAME}?start=")

    def test_a_wrong_code_links_nothing_and_says_little(self, configured, bot):
        configured.post("/api/notify/telegram/link")
        bot.push(private_message("/start not-the-code"))
        notify.poll_once()
        assert configured.get("/api/notify").json()["linked"] is False
        assert bot.last()["text"] == notify.STRANGER_REPLY

    def test_an_expired_code_is_refused(self, configured, bot):
        code = configured.post("/api/notify/telegram/link").json()["url"].split("start=")[1]
        with cursor() as conn:
            conn.execute("UPDATE user_notify SET link_expires_at='2000-01-01T00:00:00Z'")
        bot.push(private_message(f"/start {code}"))
        notify.poll_once()
        assert configured.get("/api/notify").json()["linked"] is False

    def test_a_code_is_spent_when_used(self, configured, bot):
        code = configured.post("/api/notify/telegram/link").json()["url"].split("start=")[1]
        bot.push(private_message(f"/start {code}", user_id=777))
        notify.poll_once()
        bot.push(private_message(f"/start {code}", user_id=888))
        notify.poll_once()
        assert _rows("SELECT telegram_user_id FROM user_notify")[0]["telegram_user_id"] == 777

    def test_one_phone_links_to_one_account(self, configured, bot, second_user):
        _link(configured, bot, telegram_user=777)
        _link(second_user, bot, telegram_user=777)
        assert configured.get("/api/notify").json()["linked"] is False
        assert second_user.get("/api/notify").json()["linked"] is True

    def test_connect_needs_a_bot_first(self, user, bot):
        res = user.post("/api/notify/telegram/link")
        assert res.status_code == 400
        assert user.get("/api/notify").json()["available"] is False

    def test_unlink_forgets_the_phone(self, linked, bot):
        assert linked.delete("/api/notify/telegram").json()["linked"] is False
        audit = linked.get("/api/audit").json()["events"]
        assert any(e["action"] == "notify.unlink" for e in audit)

    def test_a_group_chat_is_ignored(self, configured, bot):
        code = configured.post("/api/notify/telegram/link").json()["url"].split("start=")[1]
        update = private_message(f"/start {code}")
        update["message"]["chat"]["type"] = "group"
        bot.push(update)
        notify.poll_once()
        assert configured.get("/api/notify").json()["linked"] is False

    def test_a_stranger_gets_one_line_and_no_more(self, linked, bot):
        bot.push(private_message("hello?", user_id=999))
        notify.poll_once()
        assert bot.last()["text"] == notify.STRANGER_REPLY

    def test_the_test_message_lands(self, linked, bot):
        assert linked.post("/api/notify/test").status_code == 201
        notify.deliver()
        assert "linked to <b>tester</b>" in bot.last()["text"]


class TestWhatIsSent:
    def test_defaults_are_all_three(self, linked):
        """Plus the gate's merge, which is on because a merge that deploys
        is the thing to hear about; a tool prompt stays opt-in."""
        assert linked.get("/api/notify").json()["events"] == {
            "approval": True, "review": True, "failed": True, "prompt": False,
            "merged": True}

    def test_a_gated_run_queues_an_approval_request(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        rows = _rows("SELECT * FROM notifications WHERE run_id=?", run["id"])
        assert [r["event"] for r in rows] == ["approval"]
        assert rows[0]["status"] == "pending"
        assert notify.deliver() == 1
        sent = bot.last()
        assert "Needs approval" in sent["text"]
        assert f"{repo['owner']}/{repo['name']}" in sent["text"]
        assert "Add dark mode toggle" in sent["text"]
        assert "budget $" in sent["text"]
        assert sent["parse_mode"] == "HTML"
        assert _buttons(sent) == ["Approve", "Deny", "Open in gatekeep"]
        assert sent["reply_markup"]["inline_keyboard"][-1][0]["url"] == \
            f"https://forge.example.ts.net/runs/{run['id']}"

    def test_approve_appears_only_once_a_pin_is_set(
            self, linked, bot, repo, agent, agent_token, as_agent):
        """Minting the token needs the PIN, so it is minted first and the PIN
        cleared before the run is opened: no PIN, no Approve."""
        token = agent_token(["repo:read", "runs:write"])
        assert linked.post("/api/pin/clear", json={"current_pin": PIN}).json()["set"] is False
        res = linked.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                             "task": "Add dark mode toggle"},
                          headers=as_agent(token))
        assert res.status_code == 201, res.text
        notify.deliver()
        assert _buttons(bot.last()) == ["Deny", "Open in gatekeep"]

    def test_no_link_address_means_no_link(
            self, linked, bot, repo, agent, agent_token, as_agent):
        linked.put("/api/server/notify", json={"base_url": ""})
        _gated_run(linked, repo, agent, agent_token, as_agent)
        notify.deliver()
        assert _buttons(bot.last()) == ["Approve", "Deny"]

    def test_an_event_switched_off_sends_nothing(
            self, linked, bot, repo, agent, agent_token, as_agent):
        res = linked.patch("/api/notify", json={"events": {"approval": False}})
        assert res.json()["events"]["approval"] is False
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        assert not _rows("SELECT * FROM notifications WHERE run_id=?", run["id"])

    def test_an_unlinked_account_gets_nothing(
            self, configured, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(configured, repo, agent, agent_token, as_agent)
        assert not _rows("SELECT * FROM notifications WHERE run_id=?", run["id"])

    def test_the_message_is_title_level_only(
            self, linked, bot, repo, agent, agent_token, as_agent):
        """The task body, the branch, the policy: none of it leaves the box."""
        token = agent_token(["repo:read", "runs:write"])
        res = linked.post("/api/runs", json={
            "agent_id": agent["id"], "repo_id": repo["id"],
            "task": "Fix the login page\n\nsecret detail: the admin password is hunter2"},
            headers=as_agent(token))
        assert res.status_code == 201
        notify.deliver()
        assert "Fix the login page" in bot.last()["text"]
        assert "hunter2" not in bot.last()["text"]

    def test_repo_text_is_escaped(
            self, linked, bot, repo, agent, agent_token, as_agent):
        token = agent_token(["repo:read", "runs:write"])
        linked.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                       "task": "<b>bold</b> & co"},
                    headers=as_agent(token))
        notify.deliver()
        assert "&lt;b&gt;bold&lt;/b&gt; &amp; co" in bot.last()["text"]

    def test_a_failed_send_is_retried_then_given_up(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        bot.fail_next = (502, "Bad Gateway")
        notify.deliver()
        row = _rows("SELECT * FROM notifications WHERE run_id=?", run["id"])[0]
        assert row["status"] == "pending" and row["attempts"] == 1
        assert "Bad Gateway" in row["error"]
        with cursor() as conn:
            conn.execute("UPDATE notifications SET next_at='2000-01-01T00:00:00Z' WHERE id=?",
                         (row["id"],))
        bot.fail_next = (403, "Forbidden: bot was blocked by the user")
        notify.deliver()
        row = _rows("SELECT * FROM notifications WHERE run_id=?", run["id"])[0]
        assert row["status"] == "failed"

    def test_with_notify_off_the_outbox_fills_but_nothing_leaves(
            self, linked, bot, repo, agent, agent_token, as_agent, monkeypatch):
        monkeypatch.setattr(config, "NOTIFY_ENABLED", False)
        before = len(bot.sent())
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        assert notify.deliver() == 0
        assert _rows("SELECT status FROM notifications WHERE run_id=?",
                     run["id"])[0]["status"] == "pending"
        assert len(bot.sent()) == before


def test_action_prefixes_are_unique():
    prefixes = [spec.prefix for spec in notify.ACTIONS.values()]
    assert len(prefixes) == len(set(prefixes))


class TestDenyFromThePhone:
    def _request(self, linked, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        notify.deliver()
        return run, bot.last()

    def test_deny_label_and_prefix_come_from_the_table(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        assert _tap(bot, sent, "Deny").startswith(f"{notify.ACTIONS['deny'].prefix}:")

    def test_deny_is_one_tap(self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        bot.push(callback(_tap(bot, sent, "Deny"), message_id=sent and 101))
        notify.poll_once()
        assert linked.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "denied"
        assert bot.last("answerCallbackQuery")["text"] == "Denied."
        audit = linked.get("/api/audit").json()["events"]
        hit = next(e for e in audit if e["action"] == "run.deny")
        assert hit["actor_name"] == "tester" and "via telegram" in hit["detail"]

    def test_the_message_is_rewritten_without_its_buttons(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        bot.push(callback(_tap(bot, sent, "Deny")))
        notify.poll_once()
        notify.deliver()
        edit = bot.last("editMessageText")
        assert "Denied by tester" in edit["text"]
        assert _buttons(edit) == ["Open in gatekeep"]

    def test_a_button_works_once(self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        data = _tap(bot, sent, "Deny")
        bot.push(callback(data))
        notify.poll_once()
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET status='awaiting_approval' WHERE id=?",
                         (run["id"],))
        bot.push(callback(data))
        notify.poll_once()
        assert bot.last("answerCallbackQuery")["text"] == "Not available."
        assert linked.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "awaiting_approval"

    def test_only_the_linked_telegram_account_may_press_it(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        bot.push(callback(_tap(bot, sent, "Deny"), user_id=999))
        notify.poll_once()
        assert bot.last("answerCallbackQuery")["text"] == "Not available."
        assert linked.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "awaiting_approval"

    def test_an_expired_button_is_not_available(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        with cursor() as conn:
            conn.execute("UPDATE notify_actions SET expires_at='2000-01-01T00:00:00Z'")
        bot.push(callback(_tap(bot, sent, "Deny")))
        notify.poll_once()
        assert bot.last("answerCallbackQuery")["text"] == "Not available."

    def test_a_made_up_token_gets_the_same_answer(self, linked, bot):
        bot.push(callback("d:nonsense"))
        notify.poll_once()
        assert bot.last("answerCallbackQuery")["text"] == "Not available."

    def test_a_decision_on_the_web_retires_the_buttons(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run, sent = self._request(linked, bot, repo, agent, agent_token, as_agent)
        assert linked.post(f"/api/runs/{run['id']}/approve", headers=PIN_HEADER).status_code == 200
        notify.deliver()
        edit = bot.last("editMessageText")
        assert "Approved by tester" in edit["text"]
        original = _rows("SELECT message_id FROM notifications WHERE run_id=? AND kind='message'",
                         run["id"])[0]["message_id"]
        assert edit["message_id"] == original, "the request itself is rewritten"
        bot.push(callback(_tap(bot, sent, "Deny")))
        notify.poll_once()
        assert bot.last("answerCallbackQuery")["text"] == "Not available."
        assert linked.get(f"/api/runs/{run['id']}").json()["run"]["status"] == "queued"

    def test_a_request_decided_before_it_was_sent_is_dropped(
            self, linked, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        linked.post(f"/api/runs/{run['id']}/deny")
        assert notify.deliver() == 0
        assert _rows("SELECT status FROM notifications WHERE run_id=?",
                     run["id"])[0]["status"] == "failed"


class TestApproveNeedsThePin:
    @pytest.fixture()
    def request_(self, linked, bot, repo, agent, agent_token, as_agent):
        run = _gated_run(linked, repo, agent, agent_token, as_agent)
        assert linked.get("/api/pin").json()["set"], "agent_token set the PIN"
        notify.deliver()
        sent = bot.last()
        bot.push(callback(_tap(bot, sent, "Approve")))
        notify.poll_once()
        return run

    def test_tapping_approve_asks_for_the_pin(self, request_, bot):
        prompt = bot.last()
        assert "Reply with your gatekeep PIN" in prompt["text"]
        assert prompt["reply_markup"]["force_reply"] is True
        assert bot.last("answerCallbackQuery")["text"] == "Reply with your PIN."

    def test_the_right_pin_approves_as_the_user(self, request_, linked, bot):
        bot.push(private_message("246810", message_id=42))
        notify.poll_once()
        run = linked.get(f"/api/runs/{request_['id']}").json()["run"]
        assert run["status"] == "queued"
        assert run["approved_by"] == linked.get("/api/me").json()["user"]["id"]
        assert bot.last()["text"] == f"Approved run #{request_['id']}."
        audit = linked.get("/api/audit").json()["events"]
        hit = next(e for e in audit if e["action"] == "run.approve")
        assert hit["actor_name"] == "tester" and "via telegram" in hit["detail"]

    def test_the_digits_are_deleted_from_the_chat(self, request_, bot):
        bot.push(private_message("246810", message_id=42))
        notify.poll_once()
        deleted = [p["message_id"] for p in bot.sent("deleteMessage")]
        assert 42 in deleted, "the person's PIN message"
        prompt_id = [p for m, p in bot.calls if m == "sendMessage"
                     and "PIN" in p["text"]]
        assert prompt_id, "the prompt is deleted too"

    def test_a_wrong_pin_counts_and_says_so(self, request_, linked, bot):
        bot.push(private_message("000000"))
        notify.poll_once()
        assert bot.last()["text"].startswith("Wrong PIN (1 of 5)")
        assert linked.get(f"/api/runs/{request_['id']}").json()["run"]["status"] == "awaiting_approval"

    def test_five_wrong_pins_lock_phone_approvals(self, request_, linked, bot, monkeypatch):
        for _ in range(config.PIN_MAX_FAILURES):
            bot.push(private_message("000000"))
            notify.poll_once()
        assert "locked" in bot.last()["text"]
        state = linked.get("/api/notify").json()
        assert state["pin_locked"] is True
        # The right PIN no longer helps: nothing is waiting, and the lock holds.
        bot.push(private_message("246810"))
        notify.poll_once()
        assert linked.get(f"/api/runs/{request_['id']}").json()["run"]["status"] == "awaiting_approval"
        audit = linked.get("/api/audit").json()["events"]
        assert any(e["action"] == "pin.locked" and e["detail"] == "telegram" for e in audit)
        # And the web is locked by the same count: the lock is the account's.
        res = linked.post(f"/api/runs/{request_['id']}/approve", headers=PIN_HEADER)
        assert res.status_code == 423

    def test_a_new_pin_on_the_web_unlocks(self, request_, linked, bot):
        """Locked means the PIN is no proof of anything; only the password is."""
        with cursor() as conn:
            conn.execute("UPDATE user_pin SET locked=1, failures=5")
        assert linked.put("/api/pin", json={"pin": "1357", "current_pin": PIN}).status_code == 403
        assert linked.put("/api/pin", json={"pin": "1357", "password": "hunter2"}).json()["locked"] is False
        assert linked.get("/api/notify").json()["pin_locked"] is False

    def test_the_pin_prompt_expires(self, request_, linked, bot):
        with cursor() as conn:
            conn.execute("UPDATE notify_actions SET pin_expires_at='2000-01-01T00:00:00Z'")
        bot.push(private_message("246810"))
        notify.poll_once()
        assert "Nothing is waiting" in bot.last()["text"]
        assert linked.get(f"/api/runs/{request_['id']}").json()["run"]["status"] == "awaiting_approval"

    def test_the_pin_never_comes_back_out(self, linked, pin):
        for path in ("/api/notify", "/api/audit", "/api/me", "/api/pin"):
            assert PIN not in linked.get(path).text

    def test_removing_the_pin_removes_approve(self, linked, bot, repo, agent, agent_token, as_agent):
        token = agent_token(["repo:read", "runs:write"])
        assert linked.post("/api/pin/clear", json={"current_pin": PIN}).json()["set"] is False
        res = linked.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                             "task": "x"}, headers=as_agent(token))
        assert res.status_code == 201, res.text
        notify.deliver()
        assert "Approve" not in _buttons(bot.last())

    def test_a_run_approved_on_the_web_first_retires_the_prompt(
            self, request_, linked, bot):
        """The web decision settles every button, the PIN challenge included:
        the phone sees the decision on the message and the PIN goes nowhere."""
        linked.post(f"/api/runs/{request_['id']}/approve", headers=PIN_HEADER)
        notify.deliver()
        assert "Approved by tester" in bot.last("editMessageText")["text"]
        bot.push(private_message("246810"))
        notify.poll_once()
        assert "Nothing is waiting" in bot.last()["text"]
        run = linked.get(f"/api/runs/{request_['id']}").json()["run"]
        assert run["status"] == "queued"
        approvals = [e for e in linked.get("/api/audit").json()["events"]
                     if e["action"] == "run.approve"
                     and e["detail"].startswith(f"run #{request_['id']}")]
        assert len(approvals) == 1, "the web approval, and nothing from the phone"
        assert "telegram" not in approvals[0]["detail"]


class TestTheWorkerTellsYou:
    @pytest.fixture(autouse=True)
    def quiet_queue(self, client):
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET status='cancelled' "
                         "WHERE status IN ('queued','running')")

    def _dispatch(self, user, repo, agent):
        base = f"/api/repos/{repo['full_name']}/board"
        card = user.post(f"{base}/cards", json={"title": "Write a stub file"}).json()
        out = user.post(f"{base}/cards/{card['number']}/dispatch",
                        json={"agent_id": agent["id"]}).json()
        return out["run"], card

    def _cli(self, tmp_path, monkeypatch, body):
        script = tmp_path / "agent"
        script.write_text("#!/usr/bin/env bash\n" + body)
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setattr(config, "AGENT_CLI", str(script))

    def test_a_card_landing_in_review(self, linked, bot, repo, agent, tmp_path, monkeypatch):
        self._cli(tmp_path, monkeypatch,
                  "printf 'x\\n' > STUB.md\n"
                  "echo '{\"type\":\"result\",\"num_turns\":1,\"result\":\"done\","
                  "\"total_cost_usd\":0.42}'\n")
        run, card = self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        notify.deliver()
        text = bot.last()["text"]
        assert "Ready for review" in text
        assert f"#{card['number']} Write a stub file" in text
        assert "$0.42" in text
        assert "done" not in text.split("\n")[2], "the agent's own words stay home"

    def test_a_failed_run(self, linked, bot, repo, agent, tmp_path, monkeypatch):
        self._cli(tmp_path, monkeypatch, "echo boom >&2\nexit 3\n")
        run, card = self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        notify.deliver()
        text = bot.last()["text"]
        assert "Run failed" in text and "agent exited with code 3" in text
        assert "boom" not in text

    def test_a_failed_check(self, linked, bot, repo, agent, tmp_path, monkeypatch):
        res = linked.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                         json={"verify_cmd": "exit 7"})
        assert res.status_code == 200, res.text
        self._cli(tmp_path, monkeypatch,
                  "printf 'x\\n' > STUB.md\necho '{\"type\":\"result\",\"result\":\"ok\"}'\n")
        self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        notify.deliver()
        assert "check failed (exit 7)" in bot.last()["text"]

    def test_a_failed_run_says_why_and_what_to_try(
            self, linked, bot, repo, agent, tmp_path, monkeypatch):
        """Two sentences, gatekeep's own — the agent's words still stay home."""
        self._cli(tmp_path, monkeypatch, "echo boom >&2\nexit 3\n")
        self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        notify.deliver()
        lines = bot.last()["text"].split("\n")
        assert "The agent exited with code 3 before it finished." in lines
        assert "Open the run log for the last error, then run again." in lines
        assert "boom" not in bot.last()["text"]

    def test_a_failed_check_says_which_exit(
            self, linked, bot, repo, agent, tmp_path, monkeypatch):
        res = linked.put(f"/api/repos/{repo['full_name']}/verify-cmd",
                         json={"verify_cmd": "exit 7"})
        assert res.status_code == 200, res.text
        self._cli(tmp_path, monkeypatch,
                  "printf 'x\\n' > STUB.md\necho '{\"type\":\"result\",\"result\":\"ok\"}'\n")
        self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        notify.deliver()
        # Escaped like every other repo-derived value on the way to Telegram.
        assert "check failed with exit 7." in bot.last()["text"]
        assert "&#x27;" in bot.last()["text"]

    def test_a_run_from_before_the_diagnosis_still_reads_as_before(
            self, linked, bot, repo, agent, tmp_path, monkeypatch):
        self._cli(tmp_path, monkeypatch, "exit 3\n")
        run, _ = self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        with cursor() as conn:
            conn.execute("UPDATE agent_runs SET fail_reason='', fail_fix='' WHERE id=?",
                         (run["id"],))
            conn.execute("DELETE FROM notifications WHERE run_id=?", (run["id"],))
            notify.emit(conn, "failed", run["id"])
        notify.deliver()
        text = bot.last()["text"]
        assert "agent exited with code 3" in text
        assert "" not in text.split("\n"), "no blank line where the sentences would go"

    def test_a_run_without_a_card_is_told_when_it_finishes(
            self, linked, bot, repo, agent, tmp_path, monkeypatch):
        self._cli(tmp_path, monkeypatch, "echo '{\"type\":\"result\",\"result\":\"ok\"}'\n")
        res = linked.post("/api/runs", json={"agent_id": agent["id"], "repo_id": repo["id"],
                                             "task": "Look around"})
        assert res.status_code == 201 and res.json()["status"] == "queued"
        worker.execute(worker.claim_next())
        notify.deliver()
        assert "Ready for review" in bot.last()["text"]
        assert "Look around" in bot.last()["text"]

    def test_switched_off_stays_quiet(self, linked, bot, repo, agent, tmp_path, monkeypatch):
        linked.patch("/api/notify", json={"events": {"failed": False}})
        self._cli(tmp_path, monkeypatch, "exit 3\n")
        self._dispatch(linked, repo, agent)
        worker.execute(worker.claim_next())
        assert notify.deliver() == 0


class TestPolling:
    def test_the_offset_advances(self, linked, bot):
        bot.push(private_message("hi"))
        notify.poll_once()
        first = bot.last("getUpdates").get("offset")
        bot.push(private_message("hi again"))
        notify.poll_once()
        assert bot.last("getUpdates")["offset"] > (first or 0)

    def test_another_poller_is_reported_on_the_settings_page(self, configured, bot):
        bot.fail_next = (409, "Conflict: terminated by other getUpdates request")
        with pytest.raises(Exception):
            notify.poll_once()
        assert "another program" in configured.get("/api/server/notify").json()["telegram"]["poll_error"]
        notify.poll_once()
        assert configured.get("/api/server/notify").json()["telegram"]["poll_error"] == ""

    def test_no_bot_means_no_poll(self, user, bot):
        assert notify.poll_once() == 0
        assert not bot.calls
