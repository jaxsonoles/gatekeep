"""A connector's secret at rest: sealed with a key only this server holds.

`app_env` keeps an app's secrets in the clear, because the database file is
the boundary there and the values reach nothing but a process the owner
runs. A connector's secret is a person's own mailbox or API login, kept for
months and handed to nothing at all: the only reader is `connectors.secret_of`,
at the moment gatekeep itself makes the call. So it is sealed with AES-GCM
under a key that lives beside the database, made once on first boot, mode
0600. Losing the key loses the connectors and nothing else; a copy of the
database without it holds no credential.

The stdlib has no block cipher, so this is the one place gatekeep uses the
`cryptography` package. `relay.py` and `hostside.py` stay stdlib-only: they run
as the account, and neither ever sees a secret.
"""
from __future__ import annotations

import os
import stat
import threading

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config

KEY_PATH = config.DATA_DIR / "secrets.key"
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16

_key: bytes | None = None
_lock = threading.Lock()


class SecretError(Exception):
    """The key is unusable, or a value does not open with it."""


def load_key() -> bytes:
    """The server key, made on first call. A key file another account can
    read is refused rather than used: it would mean every connector on this
    server is already theirs."""
    global _key
    with _lock:
        if _key is not None:
            return _key
        if KEY_PATH.exists():
            mode = stat.S_IMODE(KEY_PATH.stat().st_mode)
            if mode & 0o077:
                raise SecretError(f"{KEY_PATH} is readable by other accounts "
                                  f"(mode {mode:03o}); chmod 600 it and restart")
            raw = KEY_PATH.read_bytes()
            if len(raw) != KEY_BYTES:
                raise SecretError(f"{KEY_PATH} is not a {KEY_BYTES}-byte key")
        else:
            raw = os.urandom(KEY_BYTES)
            KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
        _key = raw
        return raw


def seal(plain: str) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(load_key()).encrypt(nonce, plain.encode("utf-8"), None)


def open_sealed(blob: bytes | None) -> str:
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < NONCE_BYTES + TAG_BYTES:
        raise SecretError("not a sealed value")
    try:
        return AESGCM(load_key()).decrypt(
            bytes(blob[:NONCE_BYTES]), bytes(blob[NONCE_BYTES:]), None).decode("utf-8")
    except Exception as exc:                      # noqa: BLE001 - one sentence, no oracle
        raise SecretError("the value does not open with this server's key") from exc


def forget() -> None:
    """Drop the cached key so the next call re-reads the file. Tests only."""
    global _key
    with _lock:
        _key = None
