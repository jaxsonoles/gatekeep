"""The app's API. Each route takes (query, body) and returns (status, payload),
where payload is anything json.dumps accepts."""
from __future__ import annotations

from . import config


def health(query: dict, body: object) -> tuple[int, dict]:
    return 200, {"ok": True, "missing": config.missing()}


ROUTES = {
    ("GET", "/api/health"): health,
}
