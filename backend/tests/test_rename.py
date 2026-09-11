"""What an existing install keeps across the rename from gitit.

Three things carried the old name as a contract rather than a label: the
prefix on agent tokens, the frontmatter keys in role files, and the default
database file name. Each is read under both names; nothing writes the old one.
"""
from __future__ import annotations

import hashlib

from gatekeep import config, db, roles
from gatekeep.auth import mint_token
from gatekeep.db import cursor, now


class TestLegacyTokens:
    def test_a_token_minted_under_the_old_name_still_authenticates(
            self, user, agent, as_agent):
        full, prefix, _ = mint_token()
        old = "gitit_" + full.split("_", 1)[1]
        with cursor() as conn:
            conn.execute(
                """INSERT INTO agent_tokens (agent_id, name, prefix, token_hash,
                                             scopes, repo_id, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (agent["id"], "legacy", prefix,
                 hashlib.sha256(old.encode()).hexdigest(), "repo:read", None, now()))
        me = user.get("/api/me", headers=as_agent(old)).json()
        assert me["actor"]["kind"] == "agent"
        assert me["actor"]["id"] == agent["id"]

    def test_the_old_prefix_is_not_a_skeleton_key(self, user, agent, agent_token, as_agent):
        """Accepting the old prefix must not loosen the match: the hash still
        has to be the row's own."""
        token = agent_token(["repo:read"])
        forged = "gitit_" + token.split("_", 1)[1]
        assert user.get("/api/me", headers=as_agent(forged)).json()["actor"] is None

    def test_new_tokens_carry_the_new_name(self):
        assert mint_token()[0].startswith("gatekeep_")


class TestLegacyRoleKeys:
    OLD = "\n".join([
        "---", "name: Old Role", "model: sonnet",
        "gitit-write-scope: docs", "gitit-max-budget-usd: 1.5",
        "gitit-max-turns: 7", "gitit-timeout: 90", "gitit-restricted: true",
        "---", "Do the old thing.",
    ])

    def test_old_keys_parse_as_the_new_ones(self):
        role = roles.parse_role_file(self.OLD, "old-role")
        assert role["write_scope"] == "docs"
        assert role["max_budget_usd"] == 1.5
        assert role["max_turns"] == 7
        assert role["timeout_seconds"] == 90
        assert role["restricted"] == 1

    def test_shipped_roles_use_only_the_new_keys(self):
        for path in roles.ROLE_DIR.glob("*.md"):
            assert "gitit-" not in path.read_text(), path.name


class TestLegacyDatabase:
    def test_an_old_database_is_adopted_with_its_journal(self, tmp_path, monkeypatch):
        new = tmp_path / "gatekeep.db"
        monkeypatch.setattr(config, "DB_PATH", new)
        for suffix in ("", "-wal", "-shm"):
            (tmp_path / f"gitit.db{suffix}").write_bytes(suffix.encode() or b"db")
        assert db.adopt_legacy_db() is True
        assert new.read_bytes() == b"db"
        assert (tmp_path / "gatekeep.db-wal").exists()
        assert (tmp_path / "gatekeep.db-shm").exists()
        assert not list(tmp_path.glob("gitit.db*"))

    def test_an_existing_new_database_is_never_overwritten(self, tmp_path, monkeypatch):
        new = tmp_path / "gatekeep.db"
        new.write_bytes(b"current")
        (tmp_path / "gitit.db").write_bytes(b"stale")
        monkeypatch.setattr(config, "DB_PATH", new)
        assert db.adopt_legacy_db() is False
        assert new.read_bytes() == b"current"
        assert (tmp_path / "gitit.db").exists()

    def test_nothing_to_adopt_is_a_quiet_no(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "gatekeep.db")
        assert db.adopt_legacy_db() is False
