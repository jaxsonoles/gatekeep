"""Publishing to Community Tools — what a repo, a role and an agent share.

Three different things get listed in the catalog, for one reason: somebody on
this instance built something worth handing to the next person. What they share
is the shape of the listing — an opt-in flag, a topic list, and a catalog that
withholds your own work rather than showing it back to you — so that lives here
instead of three times over.

Publishing is human-only wherever it is wired up. For a repo it widens who may
execute a start command; for a role and an agent it hands another account the
instructions and the tool policy a run executes under. Both are authority, and
rule 1 says authority needs a human.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Iterable

from pydantic import BaseModel, Field

# A topic is a single token, the same stance rule 13 takes with a script name:
# a name that does not fit is dropped, not escaped. Topics land in URLs and in
# the catalog's filter chips, and never anywhere a shell could see them.
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
MAX_TOPICS = 8


def normalise_topics(raw: list[str]) -> list[str]:
    out: list[str] = []
    for t in raw:
        t = t.strip().lower()
        if TOPIC_RE.match(t) and t not in out:
            out.append(t)
    return out[:MAX_TOPICS]


def split_topics(stored: str) -> list[str]:
    return [t for t in stored.split(",") if t]


class PublishBody(BaseModel):
    published: bool
    topics: list[str] = Field(default_factory=list, max_length=32)


def topic_clause(alias: str) -> str:
    """SQL for "this row carries that topic".

    Comma-fenced so `ai` does not match `ai-agents`. Bind the value as
    ``f"%,{topic},%"``.
    """
    return f"(',' || {alias}.topics || ',') LIKE ?"


def topic_counts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        for t in split_topics(row["topics"]):
            counts[t] = counts.get(t, 0) + 1
    return sorted(({"name": k, "count": v} for k, v in counts.items()),
                  key=lambda t: (-t["count"], t["name"]))


def matches(row: sqlite3.Row, needle: str, *fields: str) -> bool:
    """Free-text search over a catalog row. Topics always count."""
    needle = needle.lower()
    return (needle in row["topics"]
            or any(needle in (row[f] or "").lower() for f in fields))
