"""The handful of Bot API calls gatekeep makes, over urllib.

No SDK: the surface is sendMessage, editMessageText, deleteMessage,
answerCallbackQuery, getMe and a long-polled getUpdates. Everything goes to
``config.TELEGRAM_API_BASE``, which the tests point at a fake on loopback, so
nothing in the suite can reach the real service.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from . import config


class TelegramError(Exception):
    def __init__(self, description: str, code: int = 0) -> None:
        super().__init__(description)
        self.code = code


def call(token: str, method: str, http_timeout: float = 15, **params: Any) -> Any:
    """One Bot API call. Raises TelegramError with the service's own words.

    The token is part of the URL, so any error text is scrubbed of it before
    it can reach a log, a settings page or an audit row. (`http_timeout`, not
    `timeout`: getUpdates has a parameter of that name, the long-poll window.)
    """
    url = f"{config.TELEGRAM_API_BASE}/bot{token}/{method}"
    req = urllib.request.Request(url, data=json.dumps(params).encode(),
                                 headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as res:
            data = json.loads(res.read())
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read())
        except Exception:                    # noqa: BLE001 - not a JSON body
            raise TelegramError(f"HTTP {exc.code}", exc.code) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise TelegramError(str(exc).replace(token, "…")) from None
    if not isinstance(data, dict) or not data.get("ok"):
        desc = data.get("description", "unexpected reply") if isinstance(data, dict) else "unexpected reply"
        code = data.get("error_code", 0) if isinstance(data, dict) else 0
        raise TelegramError(str(desc).replace(token, "…"), int(code or 0))
    return data.get("result")
