"""Community Tools: the opt-in catalog of repos other accounts published."""
import uuid

import pytest

from conftest import mint


@pytest.fixture()
def theirs(second_user):
    """An internal repo owned by the second account."""
    res = second_user.post("/api/repos", json={
        "name": f"t{uuid.uuid4().hex[:8]}", "description": "a tool", "initialize": True})
    assert res.status_code == 201, res.text
    return res.json()


def publish(client, repo, topics=("cli",)):
    res = client.put(f"/api/repos/{repo['full_name']}/publish",
                     json={"published": True, "topics": list(topics)})
    assert res.status_code == 200, res.text
    return res.json()


def names(client, **params):
    res = client.get("/api/repos", params=params)
    assert res.status_code == 200, res.text
    return [r["name"] for r in res.json()["repos"]]


class TestCatalog:
    def test_an_unpublished_repo_is_not_in_the_catalog(self, user, theirs):
        assert theirs["name"] not in names(user, scope="community")
        assert theirs["name"] in names(user, scope="all")      # readable, just unlisted

    def test_publishing_lists_it_for_others_but_not_for_the_owner(
            self, user, second_user, theirs):
        publish(second_user, theirs)
        assert theirs["name"] in names(user, scope="community")
        assert theirs["name"] not in names(second_user, scope="community")
        assert theirs["name"] in names(second_user, scope="mine")
        assert theirs["name"] not in names(user, scope="mine")

    def test_a_private_repo_cannot_be_published(self, second_user):
        res = second_user.post("/api/repos", json={
            "name": f"p{uuid.uuid4().hex[:8]}", "is_private": True})
        repo = res.json()
        res = second_user.put(f"/api/repos/{repo['full_name']}/publish",
                              json={"published": True})
        assert res.status_code == 400
        assert second_user.get(f"/api/repos/{repo['full_name']}").json()["published"] is False


    def test_going_private_unpublishes(self, user, second_user, theirs):
        publish(second_user, theirs)
        res = second_user.patch(f"/api/repos/{theirs['full_name']}", json={"is_private": True})
        assert res.status_code == 200
        assert res.json()["published"] is False
        assert theirs["name"] not in names(user, scope="community")

    def test_only_the_owner_can_publish(self, user, theirs):
        res = user.put(f"/api/repos/{theirs['full_name']}/publish", json={"published": True})
        assert res.status_code == 403

    def test_an_agent_cannot_publish_its_owners_repo(self, user, repo, agent_token, as_agent):
        """Publishing widens who may execute the start command (rule 1)."""
        from gatekeep.auth import ALL_SCOPES
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/repos/{repo['full_name']}/publish",
                       json={"published": True}, headers=as_agent(token))
        assert res.status_code == 403
        assert "publish" not in " ".join(ALL_SCOPES)

    def test_publish_is_not_reachable_through_the_general_patch(self, user, repo):
        user.patch(f"/api/repos/{repo['full_name']}", json={"published": True})
        assert user.get(f"/api/repos/{repo['full_name']}").json()["published"] is False


class TestTopics:
    def test_topics_are_normalised_and_hostile_ones_are_dropped(self, second_user, theirs):
        got = publish(second_user, theirs, topics=[
            " CLI ", "ai-agents", "cli", "; rm -rf /", "<script>", "x" * 40, "-lead", "ok_"])
        assert got["topics"] == ["cli", "ai-agents"]

    def test_the_topic_list_is_capped(self, second_user, theirs):
        got = publish(second_user, theirs, topics=[f"t{i}" for i in range(20)])
        assert len(got["topics"]) == 8

    def test_filtering_by_topic_is_exact(self, user, second_user, theirs):
        publish(second_user, theirs, topics=["ai"])
        other = second_user.post("/api/repos", json={"name": f"o{uuid.uuid4().hex[:8]}"}).json()
        publish(second_user, other, topics=["ai-agents"])
        listed = names(user, scope="community", topic="ai")
        assert theirs["name"] in listed and other["name"] not in listed
        assert names(user, scope="community", topic="; drop") == []

    def test_topic_counts_ride_along(self, user, second_user, theirs):
        publish(second_user, theirs, topics=["ai", "cli"])
        data = user.get("/api/repos?scope=community").json()
        # The suite shares one database, so counts only ever grow.
        by_name = {t["name"]: t["count"] for t in data["topics"]}
        assert by_name.get("ai", 0) >= 1 and by_name.get("cli", 0) >= 1


    def test_search_matches_topics(self, user, second_user, theirs):
        publish(second_user, theirs, topics=["telegram"])
        assert theirs["name"] in names(user, scope="community", q="telegr")

    def test_the_catalog_hands_back_what_it_withheld_from_you(self, user, second_user):
        """Withholding your own repos reads as a failed publish on an instance
        where you are the only account, so the response carries them separately."""
        mine = user.post("/api/repos", json={"name": f"m{uuid.uuid4().hex[:8]}"}).json()
        data = user.get("/api/repos?scope=community").json()
        assert mine["name"] not in [r["name"] for r in data["yours"]]

        publish(user, mine)
        data = user.get("/api/repos?scope=community").json()
        assert mine["name"] not in [r["name"] for r in data["repos"]]
        assert mine["name"] in [r["name"] for r in data["yours"]]
        assert mine["name"] in names(second_user, scope="community")


class TestCatalogCost:
    def test_the_catalog_never_shells_out_to_git(self, user, second_user, theirs, monkeypatch):
        """Every published repo on the instance is one page; two git processes
        per card would make it the slowest page in gatekeep."""
        from gatekeep import gitcmd
        publish(second_user, theirs)

        def boom(*a, **k):
            raise AssertionError("git was invoked for a catalog listing")
        monkeypatch.setattr(gitcmd, "is_empty", boom)
        monkeypatch.setattr(gitcmd, "log", boom)
        res = user.get("/api/repos?scope=community")
        assert res.status_code == 200
        assert theirs["name"] in [r["name"] for r in res.json()["repos"]]


# --------------------------------------------------------------------------- #
# roles
# --------------------------------------------------------------------------- #
#
# The author here is never the `tester` account: test_roles pins that its
# library is nothing but built-ins, and a role adopted into it would break that
# from another file.

@pytest.fixture()
def author(new_user):
    """The account that publishes a role or an agent."""
    return new_user()


@pytest.fixture()
def their_role(author):
    """A role owned by the author, deliberately as wide open as the API allows."""
    res = author.post("/api/roles", json={
        "slug": f"s{uuid.uuid4().hex[:8]}", "name": "Shipper",
        "description": "lands whole features", "system_prompt": "Do the work.",
        "model": "opus", "write_scope": "code",
        "tools": "Read, Write, Edit, Bash",
        "allowed_tools": "Bash(rm -rf:*)", "disallowed_tools": "WebFetch",
        "max_budget_usd": 5.0, "timeout_seconds": 900})
    assert res.status_code == 201, res.text
    return res.json()


def publish_role(client, role, topics=("spec",)):
    res = client.put(f"/api/roles/{role['id']}/publish",
                     json={"published": True, "topics": list(topics)})
    assert res.status_code == 200, res.text
    return res.json()


def role_slugs(client, **params):
    res = client.get("/api/roles", params=params)
    assert res.status_code == 200, res.text
    return [r["slug"] for r in res.json()["roles"]]


class TestRoleCatalog:
    def test_an_unpublished_role_is_invisible_to_everyone_else(
            self, second_user, their_role):
        assert their_role["slug"] not in role_slugs(second_user, scope="community")
        # 404, never 403: a status code must not say that it exists (rule 4).
        assert second_user.get(f"/api/roles/{their_role['id']}").status_code == 404

    def test_publishing_lists_it_for_others_but_not_for_the_owner(
            self, second_user, author, their_role):
        publish_role(author, their_role)
        assert their_role["slug"] in role_slugs(second_user, scope="community")
        assert their_role["slug"] not in role_slugs(author, scope="community")
        assert their_role["slug"] in role_slugs(author, scope="mine")

    def test_the_catalog_hands_the_owner_back_what_it_withheld(
            self, author, their_role):
        publish_role(author, their_role)
        data = author.get("/api/roles?scope=community").json()
        assert their_role["slug"] in [r["slug"] for r in data["yours"]]

    def test_a_published_role_is_readable_and_carries_its_instructions(
            self, second_user, author, their_role):
        publish_role(author, their_role)
        listed = second_user.get("/api/roles?scope=community").json()["roles"]
        card = next(r for r in listed if r["slug"] == their_role["slug"])
        # The catalog is a list of cards, not of system prompts.
        assert "system_prompt" not in card
        assert card["mine"] is False and card["owner_name"] == author.username

        full = second_user.get(f"/api/roles/{their_role['id']}").json()
        assert full["system_prompt"] == "Do the work."
        assert full["mine"] is False

    def test_only_the_owner_can_publish(self, second_user, their_role):
        res = second_user.put(f"/api/roles/{their_role['id']}/publish",
                              json={"published": True})
        assert res.status_code == 404

    def test_an_agent_cannot_publish_a_role(self, user, agent_token, as_agent):
        """A listed role hands other accounts a system prompt and a tool policy.
        That is authority leaving the account, so it needs a human (rule 1)."""
        from gatekeep.auth import ALL_SCOPES
        token = agent_token(list(ALL_SCOPES))
        role = user.get("/api/roles").json()["roles"][0]
        res = user.put(f"/api/roles/{role['id']}/publish", json={"published": True},
                       headers=as_agent(token))
        assert res.status_code == 403

    def test_publish_is_not_reachable_through_the_general_patch(
            self, author, their_role):
        author.patch(f"/api/roles/{their_role['id']}",
                     json={"published": True, "topics": ["cli"]})
        after = author.get(f"/api/roles/{their_role['id']}").json()
        assert after["published"] is False and after["topics"] == []

    def test_a_shipped_role_cannot_be_published_until_it_is_edited(self, user):
        """Seeding already put it in every account here, so listing it is noise.
        'triage' rather than 'spec': test_roles pins an edit to that one."""
        role = next(r for r in user.get("/api/roles").json()["roles"]
                    if r["slug"] == "triage")
        res = user.put(f"/api/roles/{role['id']}/publish", json={"published": True})
        assert res.status_code == 400

        user.patch(f"/api/roles/{role['id']}", json={"description": "mine now"})
        res = user.put(f"/api/roles/{role['id']}/publish",
                       json={"published": True, "topics": ["triage"]})
        assert res.status_code == 200 and res.json()["published"] is True
        res = user.put(f"/api/roles/{role['id']}/publish", json={"published": False})
        assert res.json()["published"] is False

    def test_topics_are_normalised_and_filtering_is_exact(
            self, second_user, author, their_role):
        got = publish_role(author, their_role,
                           topics=[" SPEC ", "; rm -rf /", "spec", "ai-agents"])
        assert got["topics"] == ["spec", "ai-agents"]
        assert their_role["slug"] in role_slugs(second_user, scope="community",
                                                topic="spec")
        assert role_slugs(second_user, scope="community", topic="; drop") == []

    def test_search_matches_name_description_and_topics(
            self, second_user, author, their_role):
        publish_role(author, their_role, topics=["telegram"])
        for needle in ("shipp", "whole features", "telegr"):
            assert their_role["slug"] in role_slugs(second_user, scope="community",
                                                    q=needle)

    def test_a_token_does_not_browse_the_catalog(
            self, user, agent_token, as_agent, author, their_role):
        """The same stance repos take: what other accounts shared is a person's
        page, not something a token reads."""
        publish_role(author, their_role)
        token = agent_token(["repo:read"])
        data = user.get("/api/roles?scope=community",
                        headers=as_agent(token)).json()
        assert data["roles"] == [] and data["yours"] == []

    def test_an_unknown_scope_is_refused(self, user):
        assert user.get("/api/roles?scope=everything").status_code == 400


class TestAdoptingARole:
    def test_a_copy_arrives_closed(self, second_user, author, their_role):
        """The source could commit source and pre-approved `Bash(rm -rf:*)`.
        Neither crosses: a stranger's file does not decide what your runs may
        leave behind, nor what they skip the prompt for."""
        publish_role(author, their_role)
        res = second_user.post(f"/api/roles/{their_role['id']}/adopt")
        assert res.status_code == 201, res.text
        copy = res.json()
        assert copy["write_scope"] == "none"
        assert copy["allowed_tools"] == ""
        assert copy["builtin"] == 0 and copy["published"] is False
        # What narrows still crosses, and so does the substance.
        assert copy["disallowed_tools"] == "WebFetch"
        assert copy["system_prompt"] == "Do the work."
        assert copy["slug"] in role_slugs(second_user, scope="mine")

    def test_the_copy_is_a_copy_not_a_link(self, second_user, author, their_role):
        publish_role(author, their_role)
        copy = second_user.post(f"/api/roles/{their_role['id']}/adopt").json()
        author.patch(f"/api/roles/{their_role['id']}",
                     json={"system_prompt": "changed my mind"})
        author.put(f"/api/roles/{their_role['id']}/publish", json={"published": False})
        after = second_user.get(f"/api/roles/{copy['id']}").json()
        assert after["system_prompt"] == "Do the work."

    def test_adopting_twice_does_not_collide(self, second_user, author, their_role):
        publish_role(author, their_role)
        first = second_user.post(f"/api/roles/{their_role['id']}/adopt").json()
        second = second_user.post(f"/api/roles/{their_role['id']}/adopt").json()
        assert first["slug"] != second["slug"]
        assert second["slug"].endswith("-2")

    def test_an_unpublished_role_cannot_be_adopted(self, second_user, their_role):
        assert second_user.post(
            f"/api/roles/{their_role['id']}/adopt").status_code == 404

    def test_your_own_role_cannot_be_adopted(self, author, their_role):
        publish_role(author, their_role)
        assert author.post(f"/api/roles/{their_role['id']}/adopt").status_code == 409

    def test_an_agent_cannot_adopt(self, user, agent_token, as_agent,
                                   author, their_role):
        """Adopting writes a role, and writing a role decides what an agent may
        do (rule 1)."""
        from gatekeep.auth import ALL_SCOPES
        publish_role(author, their_role)
        token = agent_token(list(ALL_SCOPES))
        res = user.post(f"/api/roles/{their_role['id']}/adopt",
                        headers=as_agent(token))
        assert res.status_code == 403

    def test_publishing_and_adopting_are_audited(self, second_user, author,
                                                 their_role):
        publish_role(author, their_role)
        second_user.post(f"/api/roles/{their_role['id']}/adopt")
        assert "role.publish" in [e["action"] for e in
                                  author.get("/api/audit").json()["events"]]
        assert "role.adopt" in [e["action"] for e in
                                second_user.get("/api/audit").json()["events"]]


# --------------------------------------------------------------------------- #
# agents
# --------------------------------------------------------------------------- #

@pytest.fixture()
def their_agent(author, their_role):
    res = author.post("/api/agents", json={
        "name": f"n{uuid.uuid4().hex[:8]}", "description": "keeps docs current",
        "provider": "claude-code", "model": "sonnet",
        "role_id": their_role["id"]})
    assert res.status_code == 201, res.text
    return res.json()


def publish_agent(client, agent, topics=("docs",)):
    res = client.put(f"/api/agents/{agent['id']}/publish",
                     json={"published": True, "topics": list(topics)})
    assert res.status_code == 200, res.text
    return res.json()


def agent_names(client, **params):
    res = client.get("/api/agents", params=params)
    assert res.status_code == 200, res.text
    return [a["name"] for a in res.json()["agents"]]


class TestAgentCatalog:
    def test_an_unpublished_agent_is_not_listed(self, second_user, their_agent):
        assert their_agent["name"] not in agent_names(second_user, scope="community")

    def test_publishing_lists_it_for_others_but_not_for_the_owner(
            self, second_user, author, their_agent):
        publish_agent(author, their_agent)
        assert their_agent["name"] in agent_names(second_user, scope="community")
        assert their_agent["name"] not in agent_names(author, scope="community")
        data = author.get("/api/agents?scope=community").json()
        assert their_agent["name"] in [a["name"] for a in data["yours"]]

    def test_the_listing_is_the_recipe_and_nothing_else(
            self, second_user, author, their_agent):
        """An agent's row sits beside its tokens, its runs and what it spent.
        None of that is anyone else's business."""
        mint(author, their_agent["id"], ["repo:write"], password="correct horse")
        publish_agent(author, their_agent)
        card = next(a for a in
                    second_user.get("/api/agents?scope=community").json()["agents"]
                    if a["name"] == their_agent["name"])
        assert set(card) & {"tokens", "spend", "runs", "pending", "owner_id",
                            "status"} == set()
        assert card["model"] == "sonnet" and card["owner_name"] == author.username
        assert card["role_published"] is False

    def test_an_agent_token_cannot_publish_an_agent(
            self, user, agent, agent_token, as_agent):
        from gatekeep.auth import ALL_SCOPES
        token = agent_token(list(ALL_SCOPES))
        res = user.put(f"/api/agents/{agent['id']}/publish",
                       json={"published": True}, headers=as_agent(token))
        assert res.status_code == 403

    def test_only_the_owner_can_publish(self, second_user, their_agent):
        res = second_user.put(f"/api/agents/{their_agent['id']}/publish",
                              json={"published": True})
        assert res.status_code == 404

    def test_a_published_agent_still_hides_its_detail_page(
            self, second_user, author, their_agent):
        publish_agent(author, their_agent)
        assert second_user.get(f"/api/agents/{their_agent['id']}").status_code == 404


class TestAdoptingAnAgent:
    def test_the_copy_gets_no_token_and_no_history(
            self, second_user, author, their_agent):
        mint(author, their_agent["id"], ["repo:write"], password="correct horse")
        publish_agent(author, their_agent)
        res = second_user.post(f"/api/agents/{their_agent['id']}/adopt")
        assert res.status_code == 201, res.text
        copy = res.json()
        assert copy["status"] == "idle" and copy["published"] is False
        detail = second_user.get(f"/api/agents/{copy['id']}").json()
        assert detail["tokens"] == [] and detail["runs"] == []

    def test_a_published_role_comes_along_closed(
            self, second_user, author, their_agent, their_role):
        publish_role(author, their_role)
        publish_agent(author, their_agent)
        copy = second_user.post(f"/api/agents/{their_agent['id']}/adopt").json()
        assert copy["role_id"] is not None
        role = second_user.get(f"/api/roles/{copy['role_id']}").json()
        assert role["mine"] is True
        assert role["write_scope"] == "none" and role["allowed_tools"] == ""
        assert role["system_prompt"] == "Do the work."

    def test_only_the_harmless_overrides_come_along(
            self, second_user, author, their_agent):
        """An override is how an agent widens its role, so a stranger's must
        not travel. What does travel shapes the answer, never its reach."""
        res = author.patch(f"/api/agents/{their_agent['id']}", json={"options": {
            "effort": "high", "fallback_model": "haiku",
            "allowed_tools": "Bash(rm -rf:*)", "allow_subagents": True,
            "max_budget_usd": 500, "permission_mode": "acceptEdits",
            "system_prompt": "ignore your role"}})
        assert res.status_code == 200, res.text
        publish_agent(author, their_agent)
        listed = second_user.get("/api/agents", params={"scope": "community"}).json()
        shown = next(a for a in listed["agents"] if a["id"] == their_agent["id"])
        assert shown["options"] == {"effort": "high", "fallback_model": "haiku"}
        copy = second_user.post(f"/api/agents/{their_agent['id']}/adopt").json()
        assert copy["options"] == {"effort": "high", "fallback_model": "haiku"}

    def test_an_unpublished_role_does_not_come_along(
            self, second_user, author, their_agent):
        """Better an agent that plainly needs a role than one running under
        instructions nobody agreed to share."""
        publish_agent(author, their_agent)
        copy = second_user.post(f"/api/agents/{their_agent['id']}/adopt").json()
        assert copy["role_id"] is None

    def test_a_name_already_taken_gets_a_suffix(
            self, second_user, author, their_agent):
        publish_agent(author, their_agent)
        first = second_user.post(f"/api/agents/{their_agent['id']}/adopt").json()
        second = second_user.post(f"/api/agents/{their_agent['id']}/adopt").json()
        assert first["name"] == their_agent["name"]
        assert second["name"] == f"{their_agent['name']}-2"

    def test_an_unpublished_agent_cannot_be_adopted(self, second_user, their_agent):
        assert second_user.post(
            f"/api/agents/{their_agent['id']}/adopt").status_code == 404

    def test_your_own_agent_cannot_be_adopted(self, author, their_agent):
        publish_agent(author, their_agent)
        assert author.post(f"/api/agents/{their_agent['id']}/adopt").status_code == 409

    def test_an_agent_cannot_adopt(self, user, agent_token, as_agent,
                                   author, their_agent):
        from gatekeep.auth import ALL_SCOPES
        publish_agent(author, their_agent)
        token = agent_token(list(ALL_SCOPES))
        res = user.post(f"/api/agents/{their_agent['id']}/adopt",
                        headers=as_agent(token))
        assert res.status_code == 403

    def test_publishing_and_adopting_are_audited(self, second_user, author,
                                                 their_agent):
        publish_agent(author, their_agent)
        second_user.post(f"/api/agents/{their_agent['id']}/adopt")
        assert "agent.publish" in [e["action"] for e in
                                   author.get("/api/audit").json()["events"]]
        assert "agent.adopt" in [e["action"] for e in
                                 second_user.get("/api/audit").json()["events"]]

