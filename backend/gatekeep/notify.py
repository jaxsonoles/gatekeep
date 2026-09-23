"""A message to your phone when a run needs you.

Three parts, kept apart on purpose:

* **The outbox.** A state change that a person should hear about calls
  ``emit()`` on the same connection, which writes a row. Nothing here talks to
  Telegram inside a request or inside the worker: a background thread delivers
  what is due and retries what failed, so a slow bot never slows a run.
* **The link.** The bot is the instance's, pasted once by an admin. A phone is
  each account's own: gatekeep hands out a one-time code, the person opens the bot
  with it, and from then on that Telegram account — and no other — is theirs.
* **The buttons.** Deny is one tap. Approve spends money, so it asks for the
  PIN set on the account page, and locks after too many wrong ones. Both go
  through ``runs.decide`` exactly as the web page does, as the same user, and
  the audit row says the phone did it.

What a message carries is title-level only: the repository, the card, the
agent, the outcome and the cost. Never a diff, a log line, or the agent's own
words — those stay on the server. A failed run adds one sentence of cause and
one of fix, and those are gatekeep's (``worker.diagnose``), composed from what
the worker recorded, never from what the agent wrote.
"""
from __future__ import annotations

import calendar
import html
import json
import secrets
import sqlite3
import threading
import time
from typing import Any, NamedTuple

from . import config, pin, telegram
from .auth import Actor, audit
from .db import cursor, now, set_setting, setting

# What a person may subscribe to. Approval is the one that stops work until
# somebody acts; the others are things that have already happened. `merged`
# is the gate landing a pull by itself: a merge that deploys is the thing to
# know about at 3am.
EVENTS = ("approval", "review", "failed", "prompt", "merged")
DEFAULT_EVENTS = ",".join(EVENTS)

SETTING_TOKEN = "telegram.bot_token"
SETTING_BOT = "telegram.bot_username"
SETTING_OFFSET = "telegram.offset"
SETTING_POLL_ERROR = "telegram.poll_error"
SETTING_POLLED_AT = "telegram.polled_at"
SETTING_BASE_URL = "notify.base_url"

LINK_SECONDS = 15 * 60

# What a stranger who finds the bot is told. It confirms a gatekeep exists and
# nothing else — no host, no accounts.
STRANGER_REPLY = ("This bot only sends notifications from gatekeep. "
                  "Connect it from your gatekeep account page.")


class ActionSpec(NamedTuple):
    label: str
    prefix: str
    needs_pin: bool


# Every place in this file that needs an action's label, its callback-data
# prefix, or whether it spends a PIN reads this table. Nothing derives a
# prefix from action[0] any more — a prefix is chosen here and is unique.
ACTIONS: dict[str, ActionSpec] = {
    "approve": ActionSpec("Approve", "a", True),
    "deny":    ActionSpec("Deny",    "d", False),
    "refuse":  ActionSpec("Deny",    "r", False),
}


def _pin_actions() -> list[str]:
    return [name for name, spec in ACTIONS.items() if spec.needs_pin]


class NotifyError(Exception):
    pass


# --------------------------------------------------------------------------- #
# instance settings
# --------------------------------------------------------------------------- #

def bot_token(conn: sqlite3.Connection) -> str:
    return setting(conn, SETTING_TOKEN)


def configure_telegram(conn: sqlite3.Connection, actor: Actor, token: str) -> str:
    """Point this instance at a bot. Returns its username.

    The token is checked with the service before it is kept, so the settings
    page can say which bot this is rather than "saved". Swapping to a different
    bot unlinks every phone: a link is a chat with *that* bot, and a new one
    cannot message anybody who has not pressed Start on it.
    """
    token = token.strip()
    previous = setting(conn, SETTING_BOT)
    if not token:
        for key in (SETTING_TOKEN, SETTING_BOT, SETTING_OFFSET, SETTING_POLL_ERROR):
            set_setting(conn, key, "")
        if previous:
            _unlink_everyone(conn)
        audit(conn, actor, "server.notify_set", detail="telegram bot removed")
        return ""
    try:
        me = telegram.call(token, "getMe") or {}
    except telegram.TelegramError as exc:
        raise NotifyError(f"Telegram did not accept that token: {exc}")
    username = str(me.get("username") or "")
    if not username:
        raise NotifyError("Telegram did not say what that bot is called")
    set_setting(conn, SETTING_TOKEN, token)
    set_setting(conn, SETTING_BOT, username)
    set_setting(conn, SETTING_OFFSET, "")
    set_setting(conn, SETTING_POLL_ERROR, "")
    if previous and previous != username:
        _unlink_everyone(conn)
    audit(conn, actor, "server.notify_set", detail=f"telegram bot @{username}")
    return username


def _unlink_everyone(conn: sqlite3.Connection) -> None:
    conn.execute(
        """UPDATE user_notify SET telegram_chat_id=NULL, telegram_user_id=NULL,
                  telegram_name='', linked_at=NULL, link_code=NULL,
                  link_expires_at=NULL, updated_at=?""", (now(),))
    conn.execute("UPDATE notifications SET status='failed', error='bot changed' "
                 "WHERE status='pending'")


def set_base_url(conn: sqlite3.Connection, actor: Actor, url: str) -> str:
    """Where "Open in gatekeep" points. Empty means messages carry no link."""
    url = url.strip().rstrip("/")
    if url and not (url.startswith("https://") or url.startswith("http://")):
        raise NotifyError("the address must start with https:// or http://")
    set_setting(conn, SETTING_BASE_URL, url)
    audit(conn, actor, "server.notify_set", detail=f"link address {url or 'cleared'}")
    return url


def server_json(conn: sqlite3.Connection) -> dict[str, Any]:
    """The admin's view. The token is never in it."""
    return {
        "telegram": {
            "configured": bool(bot_token(conn)),
            "bot_username": setting(conn, SETTING_BOT),
            "poll_error": setting(conn, SETTING_POLL_ERROR),
            "polled_at": setting(conn, SETTING_POLLED_AT) or None,
            "enabled": config.NOTIFY_ENABLED,
        },
        "base_url": setting(conn, SETTING_BASE_URL),
        "linked_accounts": conn.execute(
            "SELECT COUNT(*) FROM user_notify WHERE telegram_chat_id IS NOT NULL"
        ).fetchone()[0],
    }


# --------------------------------------------------------------------------- #
# per-account channel
# --------------------------------------------------------------------------- #

def channel(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM user_notify WHERE user_id=?", (user_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO user_notify (user_id, updated_at) VALUES (?,?)",
                     (user_id, now()))
        row = conn.execute("SELECT * FROM user_notify WHERE user_id=?",
                           (user_id,)).fetchone()
    return row


def events_of(row: sqlite3.Row | None) -> set[str]:
    if row is None:
        return set(EVENTS)
    return {e for e in (row["events"] or "").split(",") if e in EVENTS}


def start_link(conn: sqlite3.Connection, actor: Actor) -> dict[str, str]:
    """A one-time code and the t.me link that carries it. Whoever opens the bot
    with this code within the window becomes this account's phone."""
    bot = setting(conn, SETTING_BOT)
    if not bot_token(conn) or not bot:
        raise NotifyError("an admin has not connected a Telegram bot yet")
    channel(conn, actor.user_id)
    code = secrets.token_urlsafe(24)          # 32 chars of [A-Za-z0-9_-], what /start allows
    expires = _in(LINK_SECONDS)
    conn.execute(
        """UPDATE user_notify SET link_code=?, link_expires_at=?, updated_at=?
           WHERE user_id=?""", (code, expires, now(), actor.user_id))
    audit(conn, actor, "notify.link_start", detail="telegram")
    return {"url": f"https://t.me/{bot}?start={code}", "expires_at": expires}


def unlink(conn: sqlite3.Connection, actor: Actor) -> None:
    conn.execute(
        """UPDATE user_notify SET telegram_chat_id=NULL, telegram_user_id=NULL,
                  telegram_name='', linked_at=NULL, link_code=NULL,
                  link_expires_at=NULL, updated_at=? WHERE user_id=?""",
        (now(), actor.user_id))
    conn.execute("UPDATE notify_actions SET used_at=? WHERE user_id=? AND used_at IS NULL",
                 (now(), actor.user_id))
    audit(conn, actor, "notify.unlink", detail="telegram")


def set_events(conn: sqlite3.Connection, actor: Actor, wanted: dict[str, bool]) -> None:
    current = events_of(channel(conn, actor.user_id))
    for name, on in wanted.items():
        if name not in EVENTS:
            raise NotifyError(f"unknown event '{name}'")
        (current.add if on else current.discard)(name)
    joined = ",".join(e for e in EVENTS if e in current)
    conn.execute("UPDATE user_notify SET events=?, updated_at=? WHERE user_id=?",
                 (joined, now(), actor.user_id))
    audit(conn, actor, "notify.events", detail=joined or "none")


def retire_approvals(conn: sqlite3.Connection, user_id: int) -> None:
    """Every Approve button this account has outstanding stops working. Called
    by pin.py when the PIN is cleared or locks: a button that would only ask
    for a PIN that no longer opens anything is better gone."""
    pin_actions = _pin_actions()
    placeholders = ",".join("?" * len(pin_actions))
    conn.execute(
        f"""UPDATE notify_actions SET used_at=? WHERE user_id=? AND action IN ({placeholders})
           AND used_at IS NULL""", (now(), user_id, *pin_actions))


def user_json(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    row = channel(conn, user_id)
    bot = setting(conn, SETTING_BOT)
    linking = bool(row["link_code"]) and (row["link_expires_at"] or "") > now()
    return {
        "available": bool(bot_token(conn)) and bool(bot),
        "enabled": config.NOTIFY_ENABLED,
        "bot_username": bot,
        "linked": row["telegram_chat_id"] is not None,
        "telegram_name": row["telegram_name"],
        "linked_at": row["linked_at"],
        "link_url": f"https://t.me/{bot}?start={row['link_code']}" if linking and bot else None,
        "events": {e: e in events_of(row) for e in EVENTS},
        # The account's PIN, not the phone's: the page says whether Approve
        # will be offered, and points at the PIN page rather than editing it.
        "pin_set": pin.status(conn, user_id)["set"],
        "pin_locked": pin.status(conn, user_id)["locked"],
        "has_link": bool(setting(conn, SETTING_BASE_URL)),
    }


# --------------------------------------------------------------------------- #
# the outbox
# --------------------------------------------------------------------------- #

def _in(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))


def _run_context(conn: sqlite3.Connection, run_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT r.*, a.name AS agent_name, a.owner_id,
                  rp.name AS repo_name, u.username AS repo_owner,
                  c.number AS card_number, c.title AS card_title, c.pull_number
           FROM agent_runs r JOIN agents a ON a.id = r.agent_id
           LEFT JOIN repos rp ON rp.id = r.repo_id
           LEFT JOIN users u ON u.id = rp.owner_id
           LEFT JOIN cards c ON c.id = r.card_id
           WHERE r.id = ?""", (run_id,)).fetchone()


def _get(row: sqlite3.Row, key: str) -> Any:
    try:
        return row[key]
    except (IndexError, KeyError):
        return None


def _money(value: Any) -> str:
    return f"${value:.2f}" if isinstance(value, (int, float)) else ""


def _outcome(run: sqlite3.Row) -> str:
    """Why a run failed, from what the worker recorded — never from what the
    agent said."""
    from . import worker
    v = run["verify_status"]
    if v == "failed":
        return f"check failed (exit {run['verify_exit_code']})"
    if v == "timeout":
        return "check timed out"
    if v == "error":
        return "the check could not run"
    code = run["exit_code"]
    if code == worker.EXIT_TIMEOUT:
        return "timed out"
    if code == worker.EXIT_TURNS:
        return "stopped at the turn budget"
    if code == worker.EXIT_STALLED:
        return "went silent"
    if code is None:
        return "could not start"
    return f"agent exited with code {code}"


def compose(run: sqlite3.Row, event: str, base_url: str, note: str = "") -> tuple[str, str]:
    """The message and the page it points at. Every repo-derived value is
    escaped; the shape is gatekeep's."""
    e = html.escape
    repo = f"{run['repo_owner']}/{run['repo_name']}" if run["repo_name"] else "no repository"
    if run["card_number"]:
        subject = f"#{run['card_number']} {run['card_title']}"
    else:
        subject = (run["task"] or "").strip().splitlines()[0][:100] if run["task"] else f"run #{run['id']}"
    bits = [f"agent {e(run['agent_name'])}"]
    if event == "approval":
        head = "⏸ <b>Needs approval</b>"
        try:
            budget = json.loads(run["run_policy"] or "{}").get("max_budget_usd")
        except ValueError:
            budget = None
        bits.append(f"budget {_money(budget or config.RUN_MAX_BUDGET_USD)}")
    elif event == "review":
        # A task run has no card and nothing to review: it was asked a
        # question and it answered. Same event and the same preference —
        # "a run finished and wants your eyes" — said accurately.
        head = ("✅ <b>Automation finished</b>" if _get(run, "kind") == "task"
                else "✅ <b>Ready for review</b>")
        if run["verify_status"] == "passed":
            bits.append("check passed")
        if run["pull_number"]:
            bits.append(f"pull #{run['pull_number']}")
        if _money(run["cost_usd"]):
            bits.append(_money(run["cost_usd"]))
    elif event == "failed":
        head = "❌ <b>Run failed</b>"
        bits.append(_outcome(run))
        if _money(run["cost_usd"]):
            bits.append(_money(run["cost_usd"]))
    elif event == "prompt":
        # The tool's name and nothing of its input: the command is the agent's
        # words. Deny from here; allowing means reading it, on the page.
        head = "✋ <b>Waiting on a tool</b>"
    else:
        head = "🔔 <b>gatekeep</b>"
    lines = [f"{head} · {e(repo)}", e(subject), " · ".join(bits) + f" · run #{run['id']}"]
    if event == "failed" and run["fail_reason"]:
        # gatekeep's own two sentences (worker.diagnose), composed from what
        # the worker recorded — the same promise as the rest of the message.
        lines.append(e(run["fail_reason"]))
        lines.append(e(run["fail_fix"]))
    if note:
        lines.append(e(note))
    url = f"{base_url}/runs/{run['id']}" if base_url else ""
    return "\n".join(lines), url


def emit(conn: sqlite3.Connection, event: str, run_id: int, note: str = "",
         prompt_id: int | None = None) -> int | None:
    """Queue a message about a run for its owner, if they asked for this kind.
    Returns the outbox row id, or None when nothing will be sent.

    Called on the caller's connection so it commits with the change it reports
    on — a rolled-back transaction sends nothing.
    """
    if event not in EVENTS:
        raise ValueError(event)
    run = _run_context(conn, run_id)
    if run is None:
        return None
    ch = conn.execute("SELECT * FROM user_notify WHERE user_id=?",
                      (run["owner_id"],)).fetchone()
    if ch is None or ch["telegram_chat_id"] is None or event not in events_of(ch):
        return None
    if not bot_token(conn):
        return None
    text, url = compose(run, event, setting(conn, SETTING_BASE_URL), note)
    ts = now()
    cur = conn.execute(
        """INSERT INTO notifications (user_id, run_id, event, text, url, next_at,
                                      chat_id, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (run["owner_id"], run_id, event, text, url, ts, ch["telegram_chat_id"], ts))
    nid = cur.lastrowid
    if event == "approval":
        expires = _in(config.NOTIFY_ACTION_SECONDS)
        actions = ["deny"]
        if pin.is_usable(conn, run["owner_id"]):
            actions.insert(0, "approve")
        for action in actions:
            conn.execute(
                """INSERT INTO notify_actions (token, notification_id, user_id, run_id,
                                               action, expires_at, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (secrets.token_urlsafe(18), nid, run["owner_id"], run_id, action,
                 expires, ts))
    elif event == "prompt" and prompt_id is not None:
        # One button: Deny. It works only as long as the question is open,
        # which is at most the relay's wait.
        conn.execute(
            """INSERT INTO notify_actions (token, notification_id, user_id, run_id,
                                           action, prompt_id, expires_at, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (secrets.token_urlsafe(18), nid, run["owner_id"], run_id, "refuse",
             prompt_id, _in(config.PROMPT_SECONDS), ts))
    _wake()
    return nid


def emit_merge(conn: sqlite3.Connection, repo: sqlite3.Row, pull: sqlite3.Row,
               decision: sqlite3.Row, sha: str) -> int | None:
    """The gate merged a pull. Title-level like every other message: the
    repository, the pull, the risk, the decision id and the commit. No run
    stands behind it, so the row has none; nothing on it is a button."""
    e = html.escape
    ch = conn.execute("SELECT * FROM user_notify WHERE user_id=?",
                      (repo["owner_id"],)).fetchone()
    if ch is None or ch["telegram_chat_id"] is None or "merged" not in events_of(ch):
        return None
    if not bot_token(conn):
        return None
    base_url = setting(conn, SETTING_BASE_URL)
    lines = [f"🔀 <b>Merged by the gate</b> · {e(repo['owner_name'])}/{e(repo['name'])}",
             f"#{pull['number']} {e(pull['title'])}",
             f"risk {e(decision['risk_level'])} · decision #{decision['id']} · {e(sha[:7])}"]
    url = (f"{base_url}/{repo['owner_name']}/{repo['name']}/pulls/{pull['number']}"
           if base_url else "")
    ts = now()
    cur = conn.execute(
        """INSERT INTO notifications (user_id, event, text, url, next_at, chat_id, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (repo["owner_id"], "merged", "\n".join(lines), url, ts, ch["telegram_chat_id"], ts))
    _wake()
    return cur.lastrowid


def emit_test(conn: sqlite3.Connection, actor: Actor) -> int:
    ch = channel(conn, actor.user_id)
    if ch["telegram_chat_id"] is None:
        raise NotifyError("no phone is linked")
    ts = now()
    cur = conn.execute(
        """INSERT INTO notifications (user_id, event, text, url, next_at, chat_id, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (actor.user_id, "test",
         f"🔔 <b>gatekeep</b> · test\nThis phone is linked to <b>{html.escape(actor.name)}</b>.",
         setting(conn, SETTING_BASE_URL), ts, ch["telegram_chat_id"], ts))
    _wake()
    return cur.lastrowid


def settle(conn: sqlite3.Connection, run_id: int, line: str) -> None:
    """A run was decided, somewhere. Every button for it stops working and every
    phone that saw the request sees the decision instead."""
    ts = now()
    conn.execute("UPDATE notify_actions SET used_at=? WHERE run_id=? AND used_at IS NULL",
                 (ts, run_id))
    conn.execute(
        """UPDATE notifications SET status='failed', error='decided before it was sent'
           WHERE run_id=? AND event='approval' AND kind='message' AND status='pending'""",
        (run_id,))
    stamp = time.strftime("%H:%M UTC", time.gmtime())
    sent = conn.execute(
        """SELECT * FROM notifications WHERE run_id=? AND event='approval'
           AND kind='message' AND status='sent' AND message_id IS NOT NULL""",
        (run_id,)).fetchall()
    for row in sent:
        conn.execute(
            """INSERT INTO notifications (user_id, run_id, event, kind, text, url, next_at,
                                          chat_id, message_id, edit_of, created_at)
               VALUES (?,?,?,'edit',?,?,?,?,?,?,?)""",
            (row["user_id"], run_id, "approval",
             f"{row['text']}\n\n<i>{html.escape(line)} · {stamp}</i>", row["url"], ts,
             row["chat_id"], row["message_id"], row["id"], ts))
    if sent:
        _wake()


def settle_prompt(conn: sqlite3.Connection, prompt_id: int, line: str) -> None:
    """A tool prompt was answered or closed: its button stops working and the
    message that carried it shows the outcome."""
    ts = now()
    rows = conn.execute(
        "SELECT notification_id FROM notify_actions WHERE prompt_id=? AND used_at IS NULL",
        (prompt_id,)).fetchall()
    conn.execute("UPDATE notify_actions SET used_at=? WHERE prompt_id=? AND used_at IS NULL",
                 (ts, prompt_id))
    stamp = time.strftime("%H:%M UTC", time.gmtime())
    edited = False
    for r in rows:
        conn.execute(
            """UPDATE notifications SET status='failed', error='decided before it was sent'
               WHERE id=? AND kind='message' AND status='pending'""", (r["notification_id"],))
        sent = conn.execute(
            """SELECT * FROM notifications WHERE id=? AND kind='message'
               AND status='sent' AND message_id IS NOT NULL""",
            (r["notification_id"],)).fetchone()
        if sent is None:
            continue
        conn.execute(
            """INSERT INTO notifications (user_id, run_id, event, kind, text, url, next_at,
                                          chat_id, message_id, edit_of, created_at)
               VALUES (?,?,?,'edit',?,?,?,?,?,?,?)""",
            (sent["user_id"], sent["run_id"], "prompt",
             f"{sent['text']}\n\n<i>{html.escape(line)} · {stamp}</i>", sent["url"], ts,
             sent["chat_id"], sent["message_id"], sent["id"], ts))
        edited = True
    if edited:
        _wake()


def _keyboard(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any] | None:
    buttons: list[dict[str, str]] = []
    if row["kind"] == "message" and row["event"] in ("approval", "prompt"):
        for a in conn.execute(
                """SELECT action, token FROM notify_actions WHERE notification_id=?
                   AND used_at IS NULL ORDER BY id""", (row["id"],)):
            spec = ACTIONS[a["action"]]
            buttons.append({"text": spec.label, "callback_data": f"{spec.prefix}:{a['token']}"})
    rows = [buttons] if buttons else []
    if row["url"]:
        rows.append([{"text": "Open in gatekeep", "url": row["url"]}])
    return {"inline_keyboard": rows} if rows else None


def deliver() -> int:
    """Send what is due. Returns how many rows were attempted."""
    with cursor() as conn:
        token = bot_token(conn)
        due = conn.execute(
            """SELECT * FROM notifications WHERE status='pending' AND next_at <= ?
               ORDER BY id LIMIT 20""", (now(),)).fetchall()
    if not due:
        return 0
    if not token or not config.NOTIFY_ENABLED:
        return 0
    for row in due:
        with cursor() as conn:
            fresh = conn.execute("SELECT status FROM notifications WHERE id=?",
                                 (row["id"],)).fetchone()
            if fresh is None or fresh["status"] != "pending":
                continue
            ch = conn.execute("SELECT telegram_chat_id FROM user_notify WHERE user_id=?",
                              (row["user_id"],)).fetchone()
            if ch is None or ch["telegram_chat_id"] is None:
                conn.execute("UPDATE notifications SET status='failed', error=? WHERE id=?",
                             ("no phone linked", row["id"]))
                continue
            markup = _keyboard(conn, row)
        params: dict[str, Any] = {"chat_id": row["chat_id"], "text": row["text"],
                                  "parse_mode": "HTML",
                                  "disable_web_page_preview": True}
        if row["kind"] == "edit":
            params["message_id"] = row["message_id"]
            if row["url"]:
                params["reply_markup"] = {"inline_keyboard": [[{"text": "Open in gatekeep", "url": row["url"]}]]}
            method = "editMessageText"
        else:
            if markup:
                params["reply_markup"] = markup
            method = "sendMessage"
        try:
            result = telegram.call(token, method, **params)
            message_id = result.get("message_id") if isinstance(result, dict) else row["message_id"]
            with cursor() as conn:
                conn.execute(
                    """UPDATE notifications SET status='sent', sent_at=?, message_id=?,
                              attempts=attempts+1, error='' WHERE id=?""",
                    (now(), message_id, row["id"]))
        except telegram.TelegramError as exc:
            _record_failure(row, exc)
    return len(due)


def _record_failure(row: sqlite3.Row, exc: telegram.TelegramError) -> None:
    attempts = row["attempts"] + 1
    created = calendar.timegm(time.strptime(row["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
    age = time.time() - created
    # 400 and 403 are the service saying this message will never land — a chat
    # that blocked the bot, a message that is gone — and are not worth retrying.
    final = exc.code in (400, 403) or age > config.NOTIFY_RETRY_SECONDS
    with cursor() as conn:
        if final:
            conn.execute(
                "UPDATE notifications SET status='failed', attempts=?, error=? WHERE id=?",
                (attempts, str(exc)[:300], row["id"]))
        else:
            conn.execute(
                "UPDATE notifications SET attempts=?, error=?, next_at=? WHERE id=?",
                (attempts, str(exc)[:300], _in(min(30 * 2 ** attempts, 600)), row["id"]))


# --------------------------------------------------------------------------- #
# the bot's side: links, buttons and PINs
# --------------------------------------------------------------------------- #

def _actor_for(conn: sqlite3.Connection, user_id: int) -> Actor | None:
    row = conn.execute("SELECT id, username, disabled FROM users WHERE id=?",
                       (user_id,)).fetchone()
    if row is None or row["disabled"]:
        return None
    return Actor("user", row["id"], row["username"], row["id"])


def _reply(token: str, chat_id: int, text: str, **extra: Any) -> int | None:
    try:
        result = telegram.call(token, "sendMessage", chat_id=chat_id, text=text,
                               parse_mode="HTML", **extra)
        return result.get("message_id") if isinstance(result, dict) else None
    except telegram.TelegramError:
        return None


def _delete(token: str, chat_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    try:
        telegram.call(token, "deleteMessage", chat_id=chat_id, message_id=message_id)
    except telegram.TelegramError:
        pass


def _answer(token: str, callback_id: str, text: str) -> None:
    try:
        telegram.call(token, "answerCallbackQuery", callback_query_id=callback_id,
                      text=text, show_alert=False)
    except telegram.TelegramError:
        pass


def handle_update(update: dict[str, Any]) -> None:
    """One update from getUpdates. Anything not from a private chat is ignored:
    the bot is never added to a group on purpose, and a group is not a phone."""
    if "callback_query" in update:
        _handle_callback(update["callback_query"] or {})
        return
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    if chat.get("type") != "private" or not isinstance(chat.get("id"), int):
        return
    text = msg.get("text") or ""
    if text.startswith("/start"):
        _handle_start(chat, sender, text[6:].strip())
        return
    _handle_text(chat, sender, msg)


def _handle_start(chat: dict[str, Any], sender: dict[str, Any], code: str) -> None:
    with cursor() as conn:
        token = bot_token(conn)
        row = None
        if code:
            row = conn.execute(
                """SELECT * FROM user_notify WHERE link_code=? AND link_expires_at > ?""",
                (code, now())).fetchone()
        if row is None:
            if token and isinstance(chat.get("id"), int):
                _reply(token, chat["id"], STRANGER_REPLY)
            return
        actor = _actor_for(conn, row["user_id"])
        if actor is None:
            return
        # One phone, one account: if this Telegram account was linked elsewhere,
        # that link ends, or a button there would act as somebody else.
        conn.execute(
            """UPDATE user_notify SET telegram_chat_id=NULL, telegram_user_id=NULL,
                      telegram_name='', linked_at=NULL, updated_at=?
               WHERE telegram_user_id=? AND user_id!=?""",
            (now(), sender.get("id"), row["user_id"]))
        name = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p)
        if sender.get("username"):
            name = f"{name} (@{sender['username']})" if name else f"@{sender['username']}"
        conn.execute(
            """UPDATE user_notify SET telegram_chat_id=?, telegram_user_id=?, telegram_name=?,
                      linked_at=?, link_code=NULL, link_expires_at=NULL, updated_at=?
               WHERE user_id=?""",
            (chat["id"], sender.get("id"), name[:120], now(), now(), row["user_id"]))
        audit(conn, actor, "notify.link", detail=f"telegram {name[:80]}")
    _reply(token, chat["id"],
           f"Linked to gatekeep as <b>{html.escape(actor.name)}</b>. "
           f"You will hear from this bot when a run needs you.")


def _handle_callback(cq: dict[str, Any]) -> None:
    data = str(cq.get("data") or "")
    sender = cq.get("from") or {}
    callback_id = str(cq.get("id") or "")
    msg = cq.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    with cursor() as conn:
        token = bot_token(conn)
        if not token:
            return
        kind, _, tok = data.partition(":")
        action = conn.execute(
            """SELECT n.*, u.telegram_user_id
               FROM notify_actions n JOIN user_notify u ON u.user_id = n.user_id
               WHERE n.token=? AND n.used_at IS NULL AND n.expires_at > ?""",
            (tok, now())).fetchone() if tok else None
        # Same answer for a token that never existed, one that expired, one
        # already used, and one pressed by the wrong Telegram account: nothing
        # about a run is confirmed to anyone but its owner.
        if (action is None or kind != ACTIONS[action["action"]].prefix
                or action["telegram_user_id"] != sender.get("id")):
            _answer(token, callback_id, "Not available.")
            return
        actor = _actor_for(conn, action["user_id"])
        if actor is None:
            _answer(token, callback_id, "Not available.")
            return
        from . import prompts, runs
        if action["action"] == "refuse":
            run = conn.execute("SELECT * FROM agent_runs WHERE id=?",
                               (action["run_id"],)).fetchone()
            try:
                if run is None:
                    raise prompts.PromptNotFound("gone")
                prompts.decide(conn, actor, run, action["prompt_id"], "deny",
                               via="telegram", message="denied from the phone")
            except prompts.PromptState as exc:
                settle_prompt(conn, action["prompt_id"], "Already decided")
                _answer(token, callback_id, str(exc).capitalize() + ".")
                return
            except prompts.PromptNotFound:
                _answer(token, callback_id, "Not available.")
                return
            _answer(token, callback_id, "Denied.")
            return
        if action["action"] == "deny":
            try:
                runs.decide(conn, actor, action["run_id"], "deny", via="telegram")
            except runs.RunState as exc:
                settle(conn, action["run_id"], "Already decided")
                _answer(token, callback_id, str(exc).capitalize() + ".")
                return
            except runs.RunNotFound:
                _answer(token, callback_id, "Not available.")
                return
            _answer(token, callback_id, "Denied.")
            return
        # approve: park the action and ask for the PIN
        if not pin.is_usable(conn, action["user_id"]):
            _answer(token, callback_id, "Set a PIN in gatekeep first.")
            return
        if not isinstance(chat_id, int):
            _answer(token, callback_id, "Not available.")
            return
        pin_actions = _pin_actions()
        placeholders = ",".join("?" * len(pin_actions))
        conn.execute(
            f"""UPDATE notify_actions SET pin_expires_at=NULL
               WHERE user_id=? AND action IN ({placeholders}) AND used_at IS NULL AND id!=?""",
            (action["user_id"], *pin_actions, action["id"]))
        prompt = _reply(token, chat_id,
                        f"Reply with your gatekeep PIN to approve run #{action['run_id']}.",
                        reply_markup={"force_reply": True, "selective": True,
                                      "input_field_placeholder": "PIN"})
        conn.execute(
            "UPDATE notify_actions SET pin_expires_at=?, prompt_message_id=? WHERE id=?",
            (_in(config.NOTIFY_PIN_SECONDS), prompt, action["id"]))
    _answer(token, callback_id, "Reply with your PIN.")


def _pending_wait(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    """The newest outstanding PIN prompt for this user, whichever PIN-bearing
    action it is parked under."""
    pin_actions = _pin_actions()
    placeholders = ",".join("?" * len(pin_actions))
    return conn.execute(
        f"""SELECT * FROM notify_actions WHERE user_id=? AND action IN ({placeholders})
            AND used_at IS NULL AND pin_expires_at > ? ORDER BY id DESC LIMIT 1""",
        (user_id, *pin_actions, now())).fetchone()


def _handle_text(chat: dict[str, Any], sender: dict[str, Any], msg: dict[str, Any]) -> None:
    """A plain message. If an Approve is waiting for its PIN, this is the PIN;
    the message is deleted either way so the digits do not sit in the chat."""
    text = (msg.get("text") or "").strip()
    with cursor() as conn:
        token = bot_token(conn)
        if not token:
            return
        ch = conn.execute(
            "SELECT * FROM user_notify WHERE telegram_user_id=? AND telegram_chat_id=?",
            (sender.get("id"), chat["id"])).fetchone()
        if ch is None:
            _reply(token, chat["id"], STRANGER_REPLY)
            return
        pending = _pending_wait(conn, ch["user_id"])
        if pending is None:
            _reply(token, chat["id"],
                   "Nothing is waiting for a PIN. Tap Approve on a request first.")
            return
        _delete(token, chat["id"], msg.get("message_id"))
        actor = _actor_for(conn, ch["user_id"])
        if actor is None:
            return
        # The same guess counter as the web: a wrong PIN here is a wrong PIN
        # there, and the lock that follows holds on both.
        try:
            pin.check(conn, actor, text, via="telegram")
        except pin.Wrong as exc:
            used = config.PIN_MAX_FAILURES - exc.failures_left
            _reply(token, chat["id"],
                   f"Wrong PIN ({used} of {config.PIN_MAX_FAILURES}). Reply again.")
            return
        except (pin.Locked, pin.Unset):
            _delete(token, chat["id"], pending["prompt_message_id"])
            _reply(token, chat["id"],
                   "Wrong PIN. Your PIN is locked until you reset it with your password in gatekeep.")
            return
        from . import runs
        try:
            runs.decide(conn, actor, pending["run_id"], "approve", via="telegram")
            outcome = f"Approved run #{pending['run_id']}."
        except runs.RunState as exc:
            settle(conn, pending["run_id"], "Already decided")
            outcome = f"Run #{pending['run_id']} {exc}."
        except runs.RunNotFound:
            outcome = "Not available."
        conn.execute("UPDATE notify_actions SET used_at=COALESCE(used_at, ?) WHERE id=?",
                     (now(), pending["id"]))
        _delete(token, chat["id"], pending["prompt_message_id"])
    _reply(token, chat["id"], outcome)


def poll_once(timeout: int = 0) -> int:
    """One getUpdates round. Returns how many updates were handled."""
    with cursor() as conn:
        token = bot_token(conn)
        offset = setting(conn, SETTING_OFFSET)
    if not token:
        return 0
    params: dict[str, Any] = {"timeout": timeout,
                              "allowed_updates": ["message", "callback_query"]}
    if offset:
        params["offset"] = int(offset)
    try:
        updates = telegram.call(token, "getUpdates", http_timeout=timeout + 15,
                                **params) or []
    except telegram.TelegramError as exc:
        note = ("another program is polling this bot — is it still running "
                "somewhere else?" if exc.code == 409 else str(exc))
        with cursor() as conn:
            set_setting(conn, SETTING_POLL_ERROR, note[:300])
        raise
    with cursor() as conn:
        set_setting(conn, SETTING_POLL_ERROR, "")
        set_setting(conn, SETTING_POLLED_AT, now())
    handled = 0
    for update in updates:
        if not isinstance(update, dict):
            continue
        uid = update.get("update_id")
        try:
            handle_update(update)
        except Exception as exc:                  # noqa: BLE001 - one bad update must not stop the rest
            print(f"[gatekeep] notify: could not handle update {uid}: {exc}")
        handled += 1
        if isinstance(uid, int):
            with cursor() as conn:
                set_setting(conn, SETTING_OFFSET, str(uid + 1))
    return handled


# --------------------------------------------------------------------------- #
# the threads
# --------------------------------------------------------------------------- #

_wakeup = threading.Event()


def _wake() -> None:
    _wakeup.set()


class Notifier:
    """Two daemon threads: one drains the outbox, one long-polls the bot.

    Both are idle when no bot is configured, and start working the moment an
    admin saves one — no restart. They stop on lifespan exit; a poll in flight
    ends when its long-poll window does.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if self._threads:
            return
        for name, target in (("gatekeep-notify-send", self._send_loop),
                             ("gatekeep-notify-poll", self._poll_loop)):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        _wakeup.set()

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                deliver()
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] notify: {exc}")
            _wakeup.wait(config.NOTIFY_POLL_SECONDS)
            _wakeup.clear()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                with cursor() as conn:
                    token = bot_token(conn)
                if not token:
                    self._stop.wait(5)
                    continue
                poll_once(timeout=20)
            except telegram.TelegramError as exc:
                self._stop.wait(60 if exc.code == 409 else 15)
            except Exception as exc:              # noqa: BLE001 - keep the loop alive
                print(f"[gatekeep] notify: {exc}")
                self._stop.wait(15)
