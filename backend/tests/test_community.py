"""Community Tools: the opt-in catalog of repos other accounts published."""
import uuid

import pytest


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
        from gitit.auth import ALL_SCOPES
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
        per card would make it the slowest page in gitit."""
        from gitit import gitcmd
        publish(second_user, theirs)

        def boom(*a, **k):
            raise AssertionError("git was invoked for a catalog listing")
        monkeypatch.setattr(gitcmd, "is_empty", boom)
        monkeypatch.setattr(gitcmd, "log", boom)
        res = user.get("/api/repos?scope=community")
        assert res.status_code == 200
        assert theirs["name"] in [r["name"] for r in res.json()["repos"]]

