"""New app, app secrets, and Deploy = merge + deploy.

The template and the boot check run for real, against real processes: the
failure worth catching is an app that does not answer, and a mock answers.
Deploy uses the same fake tailscale as the deploy suite and never a real
model: New app queues a Plan run, and every test cancels it.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import uuid

import pytest

from conftest import PIN_HEADER
from gatekeep import apps, gitcmd, worker
from gatekeep.db import cursor
from test_deploy import (deploy_on, fake_tailscale, fetch, nothing_left_running,  # noqa: F401
                         quick_boot, wait_status)

WEATHER_CONFIG = '''import os
NEEDS: dict[str, str] = {"OPENWEATHER_API_KEY": "the OpenWeatherMap key"}
def secret(name): return os.environ.get(name, "")
def missing(): return [n for n in NEEDS if not secret(n)]
DATA_DIR = os.environ.get("APP_DATA_DIR", ".data")
'''


@pytest.fixture(autouse=True)
def quiet_queue(client):
    yield
    with cursor() as conn:
        conn.execute("UPDATE agent_runs SET status='cancelled' "
                     "WHERE status IN ('queued','running')")


def new_app(client, **extra):
    body = {"name": f"app{uuid.uuid4().hex[:8]}", "idea": "Weather for Chicago, 5-day",
            **extra}
    return client.post("/api/apps", json=body)


@pytest.fixture()
def app_repo(user):
    res = new_app(user)
    assert res.status_code == 201, res.text
    return res.json()["repo"]


def base(repo) -> str:
    return f"/api/repos/{repo['owner']}/{repo['name']}"


def row(repo):
    with cursor() as conn:
        return conn.execute(
            """SELECT r.*, u.username AS owner_name FROM repos r
               JOIN users u ON u.id = r.owner_id WHERE r.id=?""", (repo["id"],)).fetchone()


def branch_with(repo, branch: str, files: dict[str, str]) -> None:
    git_dir = gitcmd.repo_path(repo["owner"], repo["name"])
    parent = gitcmd.resolve(git_dir, "main")
    gitcmd.commit_files(git_dir, branch, files, "t", "t@x", "change", parent=parent)


def waiting_pull(user, repo, check: str) -> int:
    """A pull from the app's card, as a Build that finished with `check`."""
    branch_with(repo, "agent/card-1-weather", {"app/config.py": WEATHER_CONFIG})
    res = user.post(f"{base(repo)}/pulls", json={
        "title": "Weather", "head_branch": "agent/card-1-weather"})
    assert res.status_code == 201, res.text
    number = res.json()["number"]
    with cursor() as conn:
        card = conn.execute(
            "SELECT c.* FROM cards c JOIN boards b ON b.id=c.board_id WHERE b.repo_id=?",
            (repo["id"],)).fetchone()
        conn.execute("UPDATE cards SET pull_number=? WHERE id=?", (number, card["id"]))
        conn.execute("UPDATE agent_runs SET stage='implement', status='succeeded', "
                     "verify_status=? WHERE card_id=?", (check, card["id"]))
    return number


def check_in(tmp_path, files: dict[str, str]) -> subprocess.CompletedProcess:
    """Run an app repo's whole check, gatekeep's boot check included, the way
    the worker does: the owner's command, then the appended smoke."""
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    command = apps.check_command({"is_app": 1}, apps.VERIFY_CMD)
    return subprocess.run(command, shell=True, cwd=tmp_path, capture_output=True,
                          text=True, timeout=60, env=worker.check_env())


# --------------------------------------------------------------------------- #
# the template and the check
# --------------------------------------------------------------------------- #

class TestTemplate:
    def test_the_template_passes_its_own_check(self, tmp_path):
        res = check_in(tmp_path, apps.template_files("demo", "A demo"))
        assert res.returncode == 0, res.stdout + res.stderr
        assert "answered 200" in res.stdout

    def test_an_app_that_crashes_without_its_key_fails_the_check(self, tmp_path):
        files = apps.template_files("demo", "A demo")
        files["app/__main__.py"] = files["app/__main__.py"].replace(
            "    server = make_server(host, port)",
            "    if not os.environ.get('KEY'):\n        raise SystemExit(3)\n"
            "    server = make_server(host, port)")
        res = check_in(tmp_path, files)
        assert res.returncode != 0
        assert "exited with 3" in res.stdout

    def test_the_idea_is_text_in_the_readme_and_nowhere_else(self):
        files = apps.template_files("demo", "{name} $(rm -rf ~)")
        assert "$(rm -rf ~)" in files["README.md"]
        assert all("$(rm" not in text for rel, text in files.items() if rel != "README.md")

    def test_only_an_app_gets_the_boot_check(self):
        assert apps.check_command({"is_app": 0}, "pytest") == "pytest"
        cmd = apps.check_command({"is_app": 1}, "pytest")
        assert cmd.startswith("pytest && python3 -I -c ")


# --------------------------------------------------------------------------- #
# New app
# --------------------------------------------------------------------------- #

class TestNewApp:
    def test_creates_everything_and_sends_the_card_to_plan(self, user, app_repo):
        repo = row(app_repo)
        assert repo["is_app"] == 1 and repo["auto_approve"] == 1 and repo["auto_mode"] == 0
        assert repo["preview_cmd"] == apps.PREVIEW_CMD
        assert repo["verify_cmd"] == apps.VERIFY_CMD
        git_dir = gitcmd.repo_path(app_repo["owner"], app_repo["name"])
        names = {e["name"] for e in gitcmd.list_tree(git_dir, "main")}
        assert {"app", "static", "tests", "CLAUDE.md", "README.md"} <= names
        with cursor() as conn:
            board = conn.execute("SELECT * FROM boards WHERE repo_id=?",
                                 (repo["id"],)).fetchone()
            roles = {r["name"]: r["slug"] for r in conn.execute(
                """SELECT a.name, ro.slug FROM agents a JOIN agent_roles ro
                   ON ro.id = a.role_id WHERE a.id IN (?, ?, ?, ?)""",
                (board["spec_agent_id"], board["implement_agent_id"],
                 board["implement_large_agent_id"], board["endpoints_agent_id"]))}
            run = conn.execute("SELECT * FROM agent_runs WHERE repo_id=?",
                               (repo["id"],)).fetchone()
        assert roles == {"App planner": "spec", "App builder": "app",
                         "App builder (large)": "implement-large",
                         "App checker": "endpoints"}
        assert board["review_agent_id"] is None
        assert board["implement_small_agent_id"] is None
        assert run["stage"] == "spec" and run["agent_id"] == board["spec_agent_id"]
        assert run["status"] in ("queued", "awaiting_approval")

    def test_a_second_app_reuses_the_agents(self, user, app_repo):
        res = new_app(user)
        assert res.status_code == 201, res.text
        with cursor() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM agents WHERE name IN "
                "('App planner','App builder','App builder (large)','App checker') "
                "AND owner_id=(SELECT owner_id FROM repos WHERE id=?)",
                (app_repo["id"],)).fetchone()[0]
        assert count == 4

    def test_is_human_only(self, user, agent_token, as_agent):
        from gatekeep.auth import ALL_SCOPES
        headers = as_agent(agent_token(list(ALL_SCOPES)))
        res = user.post("/api/apps", json={"name": "nope", "idea": "x"}, headers=headers)
        assert res.status_code == 403

    def test_a_taken_name_is_refused(self, user, app_repo):
        res = user.post("/api/apps", json={"name": app_repo["name"], "idea": "x"})
        assert res.status_code == 409

    def test_is_audited(self, user, app_repo):
        actions = [e["action"] for e in user.get("/api/audit").json()["events"]
                   if e.get("repo_id") in (app_repo["id"], None)]
        assert {"repo.create", "board.pipeline", "issue.open", "card.dispatch"} <= set(actions)


# --------------------------------------------------------------------------- #
# secrets
# --------------------------------------------------------------------------- #

class TestSecrets:
    def test_write_only(self, user, app_repo):
        res = user.put(f"{base(app_repo)}/env/OPENWEATHER_API_KEY",
                       json={"value": "sekrit-123"})
        assert res.status_code == 200, res.text
        assert "sekrit-123" not in res.text
        page = user.get(f"{base(app_repo)}/app")
        assert "sekrit-123" not in page.text
        assert {"name": "OPENWEATHER_API_KEY", "description": "", "set": True,
                "unused": True} in page.json()["needs"]
        audit = json.dumps(user.get("/api/audit").json())
        assert "sekrit-123" not in audit and "OPENWEATHER_API_KEY" in audit

    def test_owner_only_and_private_is_404(self, user, second_user, app_repo):
        url = f"{base(app_repo)}/env/KEY"
        assert second_user.put(url, json={"value": "x"}).status_code == 404
        assert second_user.get(f"{base(app_repo)}/app").status_code == 404
        user.patch(base(app_repo), json={"is_private": False})
        assert second_user.put(url, json={"value": "x"}).status_code == 403

    def test_no_scope_reaches_a_secret(self, user, app_repo, agent_token, as_agent):
        from gatekeep.auth import ALL_SCOPES
        headers = as_agent(agent_token(list(ALL_SCOPES)))
        res = user.put(f"{base(app_repo)}/env/KEY", json={"value": "x"}, headers=headers)
        assert res.status_code == 403

    @pytest.mark.parametrize("name", ["PORT", "APP_DATA_DIR", "GATEKEEP_X",
                                      "ANTHROPIC_API_KEY", "lower", "PATH"])
    def test_gatekeeps_own_names_are_refused(self, user, app_repo, name):
        res = user.put(f"{base(app_repo)}/env/{name}", json={"value": "x"})
        assert res.status_code == 400

    def test_never_reaches_a_run_or_a_check(self, user, app_repo):
        user.put(f"{base(app_repo)}/env/KEY", json={"value": "sekrit-456"})
        assert "sekrit-456" not in worker.agent_env().values()
        assert "sekrit-456" not in worker.check_env().values()

    def test_delete(self, user, app_repo):
        user.put(f"{base(app_repo)}/env/KEY", json={"value": "x"})
        assert user.delete(f"{base(app_repo)}/env/KEY").status_code == 200
        assert user.delete(f"{base(app_repo)}/env/KEY").status_code == 404
        with cursor() as conn:
            assert apps.secret_names(conn, app_repo["id"]) == []


class TestNeeds:
    def test_read_from_a_waiting_pull(self, user, app_repo):
        waiting_pull(user, app_repo, "passed")
        needs = user.get(f"{base(app_repo)}/app").json()["needs"]
        assert needs == [{"name": "OPENWEATHER_API_KEY",
                          "description": "the OpenWeatherMap key", "set": False}]

    def test_the_code_wins_over_the_plan(self, user, app_repo):
        with cursor() as conn:
            issue = conn.execute("SELECT id FROM issues WHERE repo_id=?",
                                 (app_repo["id"],)).fetchone()
            conn.execute(
                "INSERT INTO issue_comments (issue_id, body, author_kind, author_name, "
                "created_at) VALUES (?, ?, 'agent', 'App planner', '2026-01-01')",
                (issue["id"], "## Spec\n\nPlan.\n\n## Needs\n\nOWM_KEY: the key\n"))
        assert [n["name"] for n in user.get(f"{base(app_repo)}/app").json()["needs"]] \
            == ["OWM_KEY"]
        waiting_pull(user, app_repo, "passed")
        assert [n["name"] for n in user.get(f"{base(app_repo)}/app").json()["needs"]] \
            == ["OPENWEATHER_API_KEY"]

    def test_read_from_the_plan(self):
        plan = ("Plan.\n\n## Needs\n\n- `WEATHER_KEY`: the key\nSOME_URL: where\n\n"
                "## Open questions\n\nNone.\n")
        assert apps._plan_needs(plan) == {"WEATHER_KEY": "the key", "SOME_URL": "where"}

    def test_config_is_parsed_never_run(self, tmp_path):
        marker = tmp_path / "ran"
        source = (f"open({str(marker)!r}, 'w')\n"
                  f"NEEDS = {{'A': 'a', 'B': __import__('os').getcwd()}}\n")
        assert apps._config_needs(source) == {}
        assert not marker.exists()
        assert apps._config_needs("NEEDS: dict[str, str] = {'A': 'a'}\n") == {"A": "a"}


# --------------------------------------------------------------------------- #
# Deploy
# --------------------------------------------------------------------------- #

class TestDeploy:
    def test_refuses_before_the_pin(self, user, pin, app_repo, fake_tailscale):
        user.put("/api/server/deploy", json={"enabled": False}, headers=pin)
        res = user.post(f"{base(app_repo)}/app/deploy")
        assert res.status_code == 409
        assert "deployments are off" in res.json()["detail"]

    def test_a_pull_whose_check_failed_is_refused(self, user, pin, app_repo, deploy_on):
        number = waiting_pull(user, app_repo, "failed")
        res = user.post(f"{base(app_repo)}/app/deploy", headers=pin)
        assert res.status_code == 409
        assert f"pull #{number} has not passed" in res.json()["detail"]

    def test_asks_for_the_pin(self, user, pin, app_repo, deploy_on):
        res = user.post(f"{base(app_repo)}/app/deploy")
        assert res.status_code == 428
        assert res.json()["detail"]["pin"] == "required"

    def test_a_stranger_gets_the_repo_answer(self, second_user, app_repo, deploy_on):
        assert second_user.post(f"{base(app_repo)}/app/deploy",
                                headers=PIN_HEADER).status_code == 404

    def test_merges_the_pull_then_serves_it_with_its_secret(self, user, pin, app_repo,
                                                            deploy_on):
        if shutil.which("python3") is None:
            pytest.skip("no python3 on PATH")
        number = waiting_pull(user, app_repo, "passed")
        user.put(f"{base(app_repo)}/env/OPENWEATHER_API_KEY", json={"value": "k-1"})
        res = user.post(f"{base(app_repo)}/app/deploy", headers=pin)
        assert res.status_code == 200, res.text
        assert res.json()["merged"] == number
        pull = user.get(f"{base(app_repo)}/pulls/{number}").json()["pull"]
        assert pull["state"] == "merged"

        live = wait_status(app_repo, "running")
        assert live["status"] == "running", live["detail"]
        status, body = fetch(live["port"], "/api/health")
        assert status == 200
        assert json.loads(body)["missing"] == []
        with cursor() as conn:
            assert (apps.config.APP_DATA_DIR / str(app_repo["id"])).is_dir()
            assert apps.deploy_env(conn, row(app_repo))["APP_DATA_DIR"].endswith(
                f"/{app_repo['id']}")


def test_the_app_role_ships(client):
    from gatekeep import roles
    app = next(r for r in roles.builtin_roles() if r["slug"] == "app")
    assert app["write_scope"] == "code"
    assert "Bash(sleep:*)" in app["disallowed_tools"]
