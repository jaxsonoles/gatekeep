"""Risk, findings and readiness: three separate answers.

Risk is a level decided from paths under the base branch's policy, once per
(pull, head). Findings are the review's lines in a fixed shape. Readiness
is five booleans over rows and refs, each false for a reason. None of them
is the others, and the gate that comes next composes them.
"""
from __future__ import annotations

import json

import pytest

from gatekeep import config, gitcmd, pipeline, risk, worker
from gatekeep.db import cursor

from test_evidence import _git_dir, _push, _verify, priced_coder  # noqa: F401
from test_pipeline import (_cli, card_of, comments_on, drain, new_agent, open_issue,
                           pulls_of, send, set_pipeline)


@pytest.fixture(autouse=True)
def quiet_queue(client):
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")
    yield


def _c(path, adds=1, dels=0, mode="100644", old="100644", binary=False, old_path=None):
    return {"path": path, "old_path": old_path, "status": "M", "old_mode": old,
            "new_mode": mode, "additions": adds, "deletions": dels, "binary": binary}


class TestTheBuiltinPolicy:
    @pytest.mark.parametrize("path", [
        "CLAUDE.md", "AGENTS.md", ".claude/settings.json", ".gatekeep/checks.toml",
        ".github/workflows/ci.yml", ".env", ".env.local", "backend/.env",
        "secrets.yaml", "app/auth.py", "backend/migrations/0002.sql", "schema.sql",
        "backend/gatekeep/db.py", "package.json", "package-lock.json", "uv.lock",
        "pyproject.toml", "requirements.txt", "Dockerfile", "Dockerfile.dev",
        "deploy/gatekeep.service", "dev.sh",
    ])
    def test_the_briefs_list_is_high(self, path):
        assert risk.classify([_c(path)]).level == "high"

    @pytest.mark.parametrize("paths", [["README.md"], ["docs/plan.md", "notes.txt"]])
    def test_prose_alone_and_small_is_low(self, paths):
        out = risk.classify([_c(p, 10, 5) for p in paths])
        assert out.level == "low" and out.policy_version == "builtin-1"

    def test_prose_over_the_cap_is_medium(self):
        assert risk.classify([_c("README.md", 300, 0)]).level == "medium"

    def test_code_is_medium(self):
        out = risk.classify([_c("app/views.py"), _c("README.md")])
        assert out.level == "medium" and "app/views.py is code" in out.reasons

    def test_one_high_path_makes_the_change_high(self):
        out = risk.classify([_c("README.md"), _c("db.py")])
        assert out.level == "high" and out.reasons == ["db.py is high risk by policy"]

    def test_an_executable_is_high(self):
        out = risk.classify([_c("scripts/run", mode="100755", old="000000")])
        assert out.level == "high" and "executable" in out.reasons[0]

    def test_a_rename_is_judged_by_both_names(self):
        out = risk.classify([_c("app/main.py", old_path="app/auth.py")])
        assert out.level == "high"

    @pytest.mark.parametrize("changes, why", [
        ([], "empty"),
        ([_c("logo.png", binary=True)], "binary"),
    ])
    def test_what_it_cannot_see_through_is_unclassified(self, changes, why):
        out = risk.classify(changes)
        assert out.level == "unclassified" and why in out.reasons[0]


class TestTheRepositorysFile:
    def test_it_adds_and_never_removes(self):
        policy = risk.parse_policy(
            '[high]\nglobs = ["app/payments/**"]\n[low]\nglobs = ["assets/**"]\n'
            'size_cap = 20\n', "abc")
        assert risk.classify([_c("app/payments/x.py")], policy).level == "high"
        assert risk.classify([_c("assets/a.svg", 3)], policy).level == "low"
        assert risk.classify([_c("assets/a.svg", 30)], policy).level == "medium"
        assert risk.classify([_c("db.py")], policy).level == "high", \
            "a default high cannot be removed"
        assert policy.version == "abc"

    @pytest.mark.parametrize("text, why", [
        ("= = not toml", "not valid TOML"),
        ('[high]\nglobs = "x"\n', "list of patterns"),
        ('[low]\nglobs = []\nsize_cap = "big"\n', "size_cap"),
    ])
    def test_a_bad_file_says_why(self, text, why):
        with pytest.raises(ValueError, match=why):
            risk.parse_policy(text, "v")

    def test_it_is_read_from_the_base_never_the_head(self, user, repo):
        gd = _git_dir(repo)
        base = repo["default_branch"]
        # The head tries to make db.py low. The base has no file, so the
        # builtin applies and db.py stays high.
        _push(repo, "feature", "db.py", "x = 1\n") if False else None
        parent = gitcmd.resolve(gd, base)
        gitcmd.commit_files(gd, "feature", {"db.py": "x = 1\n",
                                             ".gatekeep/risk.toml": '[low]\nglobs = ["db.py"]\n'},
                            "Someone", "s@x", "sneaky", parent=parent)
        policy = risk.load_policy(gd, base)
        assert policy.version == "builtin-1"
        out = risk.classify(gitcmd.changes(gd, base, "feature"), policy)
        assert out.level == "high"

    def test_an_unreadable_file_is_unclassified(self, user, repo):
        gd = _git_dir(repo)
        _push(repo, repo["default_branch"], ".gatekeep/risk.toml", "= = nope")
        policy = risk.load_policy(gd, repo["default_branch"])
        assert policy.error
        assert risk.classify([_c("README.md")], policy).level == "unclassified"


class TestDecisionsBindToASha:
    def _pull(self, user, repo, agent, priced_coder):
        _verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        return issue, pulls_of(user, repo)[0]

    def _page(self, user, repo, pull):
        return user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}").json()

    def test_a_pull_gets_one_decision_per_head(self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        first = self._page(user, repo, pull)["risk"]
        # The coder writes one small .txt, which the builtin policy calls prose.
        assert first["level"] == "low" and first["policy_version"] == "builtin-1"
        assert first["head_sha"] == gitcmd.resolve(_git_dir(repo), pull["head_branch"])
        again = self._page(user, repo, pull)["risk"]
        assert again["id"] == first["id"], "read twice, decided once"

    def test_a_new_commit_has_no_row_until_it_is_looked_at(
            self, user, repo, agent, priced_coder):
        _, pull = self._pull(user, repo, agent, priced_coder)
        first = self._page(user, repo, pull)["risk"]
        new_tip = _push(repo, pull["head_branch"], "docs/notes.md", "notes\n")
        with cursor() as conn:
            assert risk.lookup(conn, pull["id"], new_tip) is None
            assert risk.lookup(conn, pull["id"], first["head_sha"])["id"] == first["id"]
        second = self._page(user, repo, pull)["risk"]
        assert second["id"] != first["id"] and second["head_sha"] == new_tip


class TestFindings:
    def test_the_shape_is_parsed_and_prose_is_not(self):
        found = pipeline.review_findings(
            "Verdict: request changes\n\n"
            "- [security] block backend/x.py:12 the token is logged\n"
            "- [Correctness] note app/y.py the empty case returns None\n"
            "- [style] note a.py not a lens\n"
            "- [data] major db.py not a severity\n"
            "* [performance] block  app/z.py:3  n+1 query\n"
            "Some prose about it all.\n")
        assert [(f.lens, f.severity, f.path, f.line) for f in found] == [
            ("security", "block", "backend/x.py", 12),
            ("correctness", "note", "app/y.py", None),
            ("performance", "block", "app/z.py", 3)]
        assert found[0].text == "the token is logged"

    def test_a_reviews_findings_are_kept_against_its_head(
            self, user, repo, agent, priced_coder, talker_cli):
        reviewer = new_agent(user)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())
        talker_cli("Verdict: request changes\n\n- [security] block src/passes.txt:1 leaks\n"
                   "- [correctness] note src/passes.txt trailing newline")
        review_id = card_of(user, repo, issue["card_number"])["run_id"]
        worker.execute(worker.claim_next())
        with cursor() as conn:
            rows = conn.execute("SELECT * FROM review_findings WHERE run_id=?",
                                (review_id,)).fetchall()
            head = conn.execute("SELECT head_sha FROM agent_runs WHERE id=?",
                                (review_id,)).fetchone()["head_sha"]
            kept = pipeline.findings_for_head(conn, repo["id"], head)
        assert [r["severity"] for r in rows] == ["block", "note"]
        assert rows[0]["head_sha"] == head != ""
        assert len(kept) == 2
        events = user.get(f"/api/runs/{review_id}").json()["events"]
        assert any("kept 2 finding" in e["message"] for e in events)


@pytest.fixture()
def talker_cli(tmp_path, monkeypatch):
    def make(text: str):
        return _cli(tmp_path, monkeypatch,
                    "echo '{\"type\":\"result\",\"result\":" + json.dumps(text).replace("'", "'\\''") + "}'\n",
                    "talker")
    return make


class TestReadiness:
    def _land(self, user, repo, agent, priced_coder, talker_cli, verdict="Verdict: approve"):
        _verify(user, repo, "true")
        reviewer = new_agent(user)
        set_pipeline(user, repo, implement=agent["id"], review=reviewer["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        worker.execute(worker.claim_next())
        talker_cli(verdict)
        worker.execute(worker.claim_next())
        return issue

    def _ready(self, user, repo, pull):
        return user.get(f"/api/repos/{repo['full_name']}/pulls/{pull['number']}"
                        ).json()["readiness"]

    def test_all_true_when_everything_is_in(self, user, repo, agent, priced_coder, talker_cli):
        self._land(user, repo, agent, priced_coder, talker_cli)
        pull = pulls_of(user, repo)[0]
        ready = self._ready(user, repo, pull)
        assert ready["ready"] is True and ready["reasons"] == []
        assert all(ready[k] for k in ("check_passed", "no_blocking_findings",
                                      "up_to_date", "mergeable", "approved"))

    def test_a_push_to_the_head_turns_check_and_approval_off(
            self, user, repo, agent, priced_coder, talker_cli):
        self._land(user, repo, agent, priced_coder, talker_cli)
        pull = pulls_of(user, repo)[0]
        _push(repo, pull["head_branch"], "src/more.txt", "more\n")
        ready = self._ready(user, repo, pull)
        assert ready["check_passed"] is False and ready["approved"] is False
        assert ready["ready"] is False
        assert "stale" in " ".join(ready["reasons"])
        assert "no landed review approved this tip" in ready["reasons"]

    def test_a_base_that_moved_turns_up_to_date_off(
            self, user, repo, agent, priced_coder, talker_cli):
        self._land(user, repo, agent, priced_coder, talker_cli)
        pull = pulls_of(user, repo)[0]
        _push(repo, repo["default_branch"], "README.md", "moved\n")
        ready = self._ready(user, repo, pull)
        assert ready["up_to_date"] is False and ready["mergeable"] is True
        assert "behind the base" in " ".join(ready["reasons"])

    def test_a_conflict_turns_mergeable_off(self, user, repo, agent, priced_coder, talker_cli):
        self._land(user, repo, agent, priced_coder, talker_cli)
        pull = pulls_of(user, repo)[0]
        _push(repo, repo["default_branch"], "src/passes.txt", "conflict\n")
        ready = self._ready(user, repo, pull)
        assert ready["mergeable"] is False

    def test_a_blocking_finding_turns_findings_off(
            self, user, repo, agent, priced_coder, talker_cli):
        """A review that approves and blocks at once is contradictory; the
        block wins for readiness, as the rule says missing or mixed evidence
        is a hold."""
        self._land(user, repo, agent, priced_coder, talker_cli,
                   verdict="Verdict: approve\n\n- [data] block src/passes.txt:1 wrong shape")
        pull = pulls_of(user, repo)[0]
        ready = self._ready(user, repo, pull)
        assert ready["approved"] is True
        assert ready["no_blocking_findings"] is False and ready["ready"] is False
        assert ready["findings"][0]["severity"] == "block"

    def test_no_reviewer_means_not_approved(self, user, repo, agent, priced_coder):
        _verify(user, repo, "true")
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        ready = self._ready(user, repo, pull)
        assert ready["check_passed"] is True and ready["approved"] is False

    def test_a_repository_owed_an_endpoint_check_waits_for_it(
            self, user, repo, agent, priced_coder):
        """The pull exists without the hop only when a person opened it by
        hand; readiness still asks for the endpoint verdict on the tip."""
        _verify(user, repo, "true")
        user.put(f"/api/repos/{repo['full_name']}/preview-cmd",
                 json={"preview_cmd": "python3 -m http.server $PORT"})
        set_pipeline(user, repo, implement=agent["id"])
        issue = open_issue(user, repo)
        send(user, repo, issue["card_number"], "implement")
        drain()
        pull = pulls_of(user, repo)[0]
        checker = new_agent(user, "chk")
        set_pipeline(user, repo, implement=agent["id"], endpoints=checker["id"])
        ready = self._ready(user, repo, pull)
        assert ready["check_passed"] is False
        assert "endpoint check has not passed" in " ".join(ready["reasons"])
