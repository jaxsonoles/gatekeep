"""Reading a mailbox over IMAP, without leaving a mark on it.

Gmail takes an app password over LOGIN; a personal
Outlook account takes an access token over XOAUTH2 (`msoauth`). Every fetch
is `BODY.PEEK`, and the folder is selected read-only, so nothing here ever
flips a message to read, and nothing here can delete, move or send.

What a search asks for is a short whitelist of IMAP SEARCH words
(`parse_query`), never a raw search string: the query is a field a person
types, and later a field an agent fills in, and neither gets to compose IMAP.
"""
from __future__ import annotations

import email
import email.message
import imaplib
import re
import shlex
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Any

MAX_SNIPPET = 400
MAX_BODY = 20_000
MAX_LIMIT = 50
TIMEOUT = 30

FLAGS = {"ALL", "UNSEEN", "SEEN", "ANSWERED", "UNANSWERED", "FLAGGED", "UNFLAGGED", "RECENT"}
FIELDS = {"FROM", "TO", "CC", "SUBJECT"}
DATES = {"SINCE", "BEFORE", "ON"}
DATE_RE = re.compile(r"^\d{1,2}-[A-Z][a-z]{2}-\d{4}$")
UID_RE = re.compile(r"^\d{1,12}$")


class MailError(Exception):
    """Connecting, signing in or reading failed; the message is for the person."""


def parse_query(text: str) -> list[str]:
    """`UNSEEN FROM "bob@x" SINCE 3-Sep-2026` -> the SEARCH arguments, each
    checked. A word off the list is refused rather than passed through."""
    try:
        parts = shlex.split(text or "")
    except ValueError as exc:
        raise MailError(f"the search does not parse: {exc}") from exc
    out: list[str] = []
    i = 0
    while i < len(parts):
        word = parts[i].upper()
        if word in FLAGS:
            out.append(word)
            i += 1
            continue
        if word in FIELDS or word in DATES:
            if i + 1 >= len(parts):
                raise MailError(f"{word} needs a value after it")
            value = parts[i + 1]
            if word in DATES:
                if not DATE_RE.match(value):
                    raise MailError("a date is written d-Mon-yyyy, like 3-Sep-2026")
                out += [word, value]
            else:
                if not value or any(c in value for c in '"\\\r\n'):
                    raise MailError(f"{word} takes plain text, without quotes or backslashes")
                out += [word, f'"{value}"']
            i += 2
            continue
        raise MailError(f"'{parts[i]}' is not a word a mail search understands "
                        f"({', '.join(sorted(FLAGS | FIELDS | DATES))})")
    return out or ["ALL"]


def _decode(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:  # noqa: BLE001 - malformed headers are common in the wild
        return raw.strip()


def _text_part(message: email.message.Message) -> str:
    """The first readable text of the body: text/plain, else text/html with
    its tags dropped, else nothing."""
    candidates = message.walk() if message.is_multipart() else [message]
    html = ""
    for part in candidates:
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        if kind == "text/plain":
            return text
        html = html or text
    if html:
        html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        return re.sub(r"<[^>]+>", " ", html)
    return ""


def _snippet(message: email.message.Message) -> str:
    lines = [line.strip() for line in _text_part(message).splitlines()]
    body = " ".join(line for line in lines if line and not line.startswith(">"))
    return body[:MAX_SNIPPET]


def _date(message: email.message.Message) -> str:
    try:
        sent = parsedate_to_datetime(message.get("Date", ""))
        return sent.isoformat() if sent else ""
    except (TypeError, ValueError):
        return ""


def _connect(cfg: dict[str, Any]) -> imaplib.IMAP4:
    host = str(cfg.get("host") or "")
    tls = bool(cfg.get("tls", True))
    port = int(cfg.get("port") or (993 if tls else 143))
    try:
        if tls:
            return imaplib.IMAP4_SSL(host, port, timeout=TIMEOUT)
        return imaplib.IMAP4(host, port, timeout=TIMEOUT)
    except OSError as exc:
        raise MailError(f"could not reach {host}:{port}: {exc}") from exc


def _login(client: imaplib.IMAP4, cfg: dict[str, Any], secret: dict[str, Any]) -> None:
    auth = cfg.get("auth")
    address = str(cfg.get("address") or "")
    try:
        if auth == "password":
            client.login(address, str(secret.get("password") or ""))
        elif auth == "xoauth2":
            # RFC 7628 SASL string; imaplib base64-encodes it and adds the CRLF.
            payload = f"user={address}\x01auth=Bearer {secret.get('access_token', '')}\x01\x01"
            client.authenticate("XOAUTH2", lambda _challenge: payload.encode())
        else:
            raise MailError(f"unknown auth mode {auth!r}")
    except imaplib.IMAP4.error as exc:
        raise MailError(f"login rejected: {exc}") from exc


def _session(cfg: dict[str, Any], secret: dict[str, Any]) -> imaplib.IMAP4:
    client = _connect(cfg)
    try:
        _login(client, cfg, secret)
        status, _ = client.select(str(cfg.get("folder") or "INBOX"), readonly=True)
        if status != "OK":
            raise MailError(f"could not open folder {cfg.get('folder') or 'INBOX'}")
    except BaseException:
        _close(client)
        raise
    return client


def _close(client: imaplib.IMAP4) -> None:
    try:
        client.logout()
    except Exception:  # noqa: BLE001
        pass


def _fetch(client: imaplib.IMAP4, uid: bytes) -> email.message.Message | None:
    status, payload = client.uid("FETCH", uid, "(BODY.PEEK[])")
    if status != "OK" or not payload or not isinstance(payload[0], tuple):
        return None
    return email.message_from_bytes(payload[0][1])


def search(cfg: dict[str, Any], secret: dict[str, Any], query: str = "UNSEEN",
           limit: int = 15) -> list[dict[str, Any]]:
    """The newest messages matching `query`, headers and a snippet each."""
    criteria = parse_query(query)
    limit = max(1, min(int(limit or 15), MAX_LIMIT))
    client = _session(cfg, secret)
    try:
        status, data = client.uid("SEARCH", None, *criteria)
        if status != "OK":
            raise MailError(f"search failed ({status})")
        uids = data[0].split()[-limit:] if data and data[0] else []
        out: list[dict[str, Any]] = []
        for uid in reversed(uids):
            parsed = _fetch(client, uid)
            if parsed is None:
                continue
            out.append({
                "uid": uid.decode(),
                "message_id": _decode(parsed.get("Message-ID")),
                "subject": _decode(parsed.get("Subject")) or "(no subject)",
                "from": _decode(parsed.get("From")),
                "to": _decode(parsed.get("To")),
                "date": _date(parsed),
                "snippet": _snippet(parsed),
            })
        return out
    finally:
        _close(client)


def read(cfg: dict[str, Any], secret: dict[str, Any], uid: str) -> dict[str, Any]:
    """One message in full: the headers that matter and the text body."""
    uid = str(uid or "").strip()
    if not UID_RE.match(uid):
        raise MailError("uid is the number search returned")
    client = _session(cfg, secret)
    try:
        parsed = _fetch(client, uid.encode())
        if parsed is None:
            raise MailError(f"no message with uid {uid}")
        body = _text_part(parsed)
        return {
            "uid": uid,
            "message_id": _decode(parsed.get("Message-ID")),
            "subject": _decode(parsed.get("Subject")) or "(no subject)",
            "from": _decode(parsed.get("From")),
            "to": _decode(parsed.get("To")),
            "cc": _decode(parsed.get("Cc")),
            "date": _date(parsed),
            "body": body[:MAX_BODY],
            "truncated": len(body) > MAX_BODY,
        }
    finally:
        _close(client)


def probe(cfg: dict[str, Any], secret: dict[str, Any]) -> str:
    """Sign in, open the folder, count. What Test reports."""
    client = _session(cfg, secret)
    try:
        status, data = client.uid("SEARCH", None, "ALL")
        count = len(data[0].split()) if status == "OK" and data and data[0] else 0
        return f"signed in as {cfg.get('address')}; {count} messages in {cfg.get('folder') or 'INBOX'}"
    finally:
        _close(client)
