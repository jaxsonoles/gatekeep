"""What a run actually said, kept whole.

The run log is a reduction: one line per turn, a tool name and the first
argument, and nothing of what the tool answered. That is the right thing to
read while a run is going and the wrong thing to debug one with, because the
question afterwards is always "what did it see that made it do that?", and the
answer was in a tool result the log threw away.

So the raw stream is kept too, one gzip file per run beside the database.
Nothing in a run's decisions changes; this only stops forgetting them. It is
the owner's to read and nobody else's: a transcript carries the contents of
every file the agent opened.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

from . import config

# How much of one tool input or result a reader is shown. A whole-file Read
# lands here verbatim; the first part says what it was.
FIELD_CHARS = 20000


def path_for(run_id: int) -> Path:
    return config.TRANSCRIPT_DIR / f"run-{run_id}.jsonl.gz"


class Writer:
    """Appends stdout lines as they arrive. Never raises into the run: a disk
    that fills is a transcript that stops, not a run that fails."""

    def __init__(self, run_id: int) -> None:
        self.path = path_for(run_id)
        self.written = 0
        self.truncated = False
        self.failed = ""
        self._fh = None
        try:
            config.TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
            self._fh = gzip.open(self.path, "wt", encoding="utf-8")
        except OSError as exc:
            self.failed = str(exc)

    def write(self, line: str) -> None:
        if self._fh is None or self.truncated:
            return
        size = len(line.encode("utf-8")) + 1
        try:
            if self.written + size > config.TRANSCRIPT_MAX_BYTES:
                self.truncated = True
                self._fh.write(json.dumps({"type": "gatekeep", "subtype": "truncated",
                                           "kept_bytes": self.written}) + "\n")
                return
            self._fh.write(line + "\n")
            self.written += size
        except OSError as exc:
            self.failed = self.failed or str(exc)
            self.close()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    @property
    def kept(self) -> bool:
        return not self.failed and self.written > 0


def _clip(text: str) -> str:
    if len(text) <= FIELD_CHARS:
        return text
    return text[:FIELD_CHARS] + f"\n… {len(text) - FIELD_CHARS} more characters …"


def _result_text(content: Any) -> str:
    """A tool result is a string or a list of blocks; only text is kept."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        bits = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                bits.append(str(part.get("text", "")))
            elif isinstance(part, dict):
                bits.append(f"[{part.get('type', 'block')}]")
        return "\n".join(bits)
    return "" if content is None else str(content)


def entries(path: Path) -> tuple[list[dict[str, Any]], bool]:
    """The stream reduced to what a reader wants: each tool call paired with
    what it got back, the text between, and the result at the end. Returns
    (entries, truncated)."""
    out: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    truncated = False
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            etype = ev.get("type")
            if etype == "gatekeep" and ev.get("subtype") == "truncated":
                truncated = True
            elif etype == "system" and ev.get("subtype") == "init":
                out.append({"kind": "system", "model": ev.get("model", ""),
                            "tools": [t for t in ev.get("tools") or []
                                      if isinstance(t, str)]})
            elif etype == "assistant":
                for part in (ev.get("message") or {}).get("content") or []:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") == "text" and (part.get("text") or "").strip():
                        out.append({"kind": "text", "text": _clip(part["text"].strip())})
                    elif part.get("type") == "tool_use":
                        entry = {"kind": "tool", "name": str(part.get("name", "tool")),
                                 "input": _clip(json.dumps(part.get("input") or {},
                                                           indent=2, ensure_ascii=False)),
                                 "result": None, "is_error": False}
                        out.append(entry)
                        if isinstance(part.get("id"), str):
                            by_id[part["id"]] = entry
            elif etype == "user":
                for part in (ev.get("message") or {}).get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "tool_result":
                        entry = by_id.get(part.get("tool_use_id", ""))
                        if entry is None:
                            continue
                        entry["result"] = _clip(_result_text(part.get("content")))
                        entry["is_error"] = bool(part.get("is_error"))
            elif etype == "result":
                out.append({"kind": "result",
                            "text": _clip(str(ev.get("result") or "")),
                            "cost_usd": ev.get("total_cost_usd"),
                            "num_turns": ev.get("num_turns")})
    return out, truncated
