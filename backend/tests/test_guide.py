"""The in-app Guide (frontend/src/guide) has to keep up with the code. These
pin the parts that are enumerable: a scope, a stage, a column role or a
shipped role that the Guide never names is a feature nobody explained."""
from __future__ import annotations

import re
from pathlib import Path

from gatekeep import config
from gatekeep.auth import ALL_SCOPES
from gatekeep.connectors import KIND_LABELS as CONNECTOR_KINDS
from gatekeep.pipeline import STAGES
from gatekeep.routers.boards import ROLES as COLUMN_ROLES

GUIDE_DIR = config.ROOT / "frontend" / "src" / "guide"
ROLES_DIR = Path(config.ROOT) / "backend" / "gatekeep" / "roles"


def _sections() -> list[tuple[str, str]]:
    index = (GUIDE_DIR / "index.ts").read_text()
    files = re.findall(r"from '\./([\w-]+)\.md\?raw'", index)
    ids = re.findall(r"\{ id: '([\w-]+)'", index)
    assert files and len(files) == len(ids), "index.ts imports and rows disagree"
    return list(zip(ids, files))


def _text() -> str:
    return "\n".join(p.read_text() for p in sorted(GUIDE_DIR.glob("*.md")))


def test_index_matches_files():
    sections = _sections()
    ids = [i for i, _ in sections]
    assert len(set(ids)) == len(ids), "duplicate section id"
    on_disk = {p.stem for p in GUIDE_DIR.glob("*.md")}
    listed = {f for _, f in sections}
    assert listed == on_disk, f"listed but missing: {listed - on_disk}; unlisted: {on_disk - listed}"
    for _, f in sections:
        assert (GUIDE_DIR / f"{f}.md").read_text().strip(), f"{f}.md is empty"


def test_every_scope_is_explained():
    text = _text()
    for scope in ALL_SCOPES:
        assert f"`{scope}`" in text, f"scope {scope} is not in the Guide"


def test_every_stage_is_explained():
    text = _text().lower()
    for stage in STAGES:
        assert stage in text, f"stage {stage} is not in the Guide"


def test_every_column_role_is_explained():
    text = _text().lower()
    for role in COLUMN_ROLES:
        assert re.search(rf"\b{role}\b", text), f"column role {role} is not in the Guide"


def test_every_shipped_role_is_explained():
    text = _text()
    for path in ROLES_DIR.glob("*.md"):
        name = re.search(r"^name:\s*(.+)$", path.read_text(), re.M).group(1).strip()
        # Not \b: a name that ends in a bracket, like Implement (small), has no
        # word boundary after it.
        assert re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text), \
            f"shipped role {name} is not in the Guide"


def test_every_connector_kind_is_explained():
    text = _text()
    for kind, label in CONNECTOR_KINDS.items():
        assert f"**{label}**" in text, f"connector kind {kind} ({label}) is not in the Guide"


def test_old_name_stays_out():
    # tests/test_rename.py lists the only places the old name may appear.
    assert "gitit" not in _text().lower()
