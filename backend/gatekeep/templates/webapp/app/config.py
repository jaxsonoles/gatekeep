"""Settings from the environment. Nothing secret is ever written in the repo.

NEEDS lists every secret the app reads, as NAME: what it is. gatekeep shows
the owner a field for each one, and hands the values to the running app as
environment variables. The app must still start and serve its page when one
is missing, and say which.
"""
from __future__ import annotations

import os
from pathlib import Path

NEEDS: dict[str, str] = {}

# Kept across redeploys when gatekeep runs the app; a local folder otherwise.
DATA_DIR = Path(os.environ.get("APP_DATA_DIR")
                or Path(__file__).resolve().parent.parent / ".data")


def secret(name: str) -> str:
    return os.environ.get(name, "")


def missing() -> list[str]:
    return [name for name in NEEDS if not secret(name)]
