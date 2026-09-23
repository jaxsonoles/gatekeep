"""Microsoft's device-code sign-in, for a personal Outlook mailbox.

Microsoft ended Basic Authentication for outlook.com, hotmail.com and
live.com on 2024-09-16, so there is no app password for those: IMAP wants an
OAuth2 access token over XOAUTH2, which means an Azure app registration
(public client, device-code flow allowed) and one interactive sign-in. The
person starts it on their account page, gets a code and a link, signs in on
any browser, and gatekeep polls until Microsoft hands back a refresh token.
From then on `refresh` is silent.

Three calls to one authority, stdlib only. The authority is
`GATEKEEP_MS_OAUTH_API`, which the tests point at a dead port and, for the
one flow they exercise, at a fake on loopback (rule 23's stance).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config

SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
TIMEOUT = 20


class OAuthError(Exception):
    """No token, and a sentence for the person."""


def _post(path: str, fields: dict[str, str]) -> dict[str, Any]:
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        f"{config.MS_OAUTH_API.rstrip('/')}{path}", data=data, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            body = res.read()
    except urllib.error.HTTPError as exc:
        # The token endpoint says "still waiting" with a 400 and a JSON body.
        body = exc.read()
    except (urllib.error.URLError, OSError) as exc:
        raise OAuthError(f"could not reach Microsoft: {exc}") from exc
    try:
        got = json.loads(body or b"{}")
    except ValueError as exc:
        raise OAuthError("Microsoft answered with something that is not JSON") from exc
    return got if isinstance(got, dict) else {}


def device_start(client_id: str) -> dict[str, Any]:
    """Begin the flow. Returns Microsoft's own fields: `device_code` (what
    gatekeep polls with), `user_code` and `verification_uri` (what the person
    types where), `expires_in` and `interval`."""
    got = _post("/oauth2/v2.0/devicecode", {"client_id": client_id, "scope": SCOPE})
    if "device_code" not in got or "user_code" not in got:
        raise OAuthError(got.get("error_description") or got.get("error")
                         or "Microsoft did not start a sign-in")
    return got


def device_poll(client_id: str, device_code: str) -> dict[str, Any] | None:
    """One poll. The token set when the person has signed in, None while
    Microsoft says to keep waiting, OAuthError when the flow is over."""
    got = _post("/oauth2/v2.0/token", {"grant_type": DEVICE_GRANT, "client_id": client_id,
                                       "device_code": device_code})
    if got.get("access_token"):
        return got
    error = got.get("error", "")
    if error in ("authorization_pending", "slow_down"):
        return None
    raise OAuthError({
        "expired_token": "the sign-in code expired before it was used; start again",
        "authorization_declined": "the sign-in was declined",
    }.get(error, got.get("error_description") or error or "Microsoft refused the sign-in"))


def refresh(client_id: str, refresh_token: str) -> tuple[str, str]:
    """An access token for now, and the refresh token to keep (Microsoft
    rotates them, and an old one may stop working)."""
    got = _post("/oauth2/v2.0/token", {"grant_type": "refresh_token", "client_id": client_id,
                                       "refresh_token": refresh_token, "scope": SCOPE})
    token = got.get("access_token")
    if not token:
        raise OAuthError("the Microsoft sign-in has lapsed; sign in again: "
                         + (got.get("error_description") or got.get("error") or "no detail"))
    return str(token), str(got.get("refresh_token") or "")
