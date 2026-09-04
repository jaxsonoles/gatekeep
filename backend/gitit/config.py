"""Runtime configuration. Everything is overridable by environment variable so
the same code runs from a checkout, a systemd unit, or a container."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = Path(os.environ.get("GITIT_DATA_DIR", ROOT / "data")).resolve()
REPOS_DIR = DATA_DIR / "repos"
DB_PATH = Path(os.environ.get("GITIT_DB_PATH", DATA_DIR / "gitit.db"))

HOST = os.environ.get("GITIT_HOST", "127.0.0.1")
PORT = int(os.environ.get("GITIT_PORT", "8811"))

# The single local account created on first boot.
BOOTSTRAP_USER = os.environ.get("GITIT_USER", "local")
BOOTSTRAP_PASSWORD = os.environ.get("GITIT_PASSWORD", "gitit")
BOOTSTRAP_EMAIL = os.environ.get("GITIT_EMAIL", "local@gitit.local")

SESSION_TTL_DAYS = int(os.environ.get("GITIT_SESSION_TTL_DAYS", "30"))

# Blobs larger than this are never sent to the browser as text.
MAX_BLOB_BYTES = int(os.environ.get("GITIT_MAX_BLOB_BYTES", str(2 * 1024 * 1024)))

CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "GITIT_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if o.strip()
]


def ensure_dirs() -> None:
    REPOS_DIR.mkdir(parents=True, exist_ok=True)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
