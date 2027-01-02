# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24336, #24338: a tag or share that is saved is not reported as failed because search was not updated."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import knowledge_collaboration as collaboration
from api import knowledge_tags as tag_routes
from api import knowledge_verification as verification
from auth_middleware import check_admin_permission
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge.tags import TagsMixin
from knowledge.versioning import VersioningMixin
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._storing_kb import StoringFakeKB

_FACT = "11111111-1111-1111-1111-111111111111"
_META = {"owner_id": "u1", "visibility": "private", "tags": ["old"]}
_BEHIND = "Saved; search has not been updated yet."
_OWNER = {"user_id": "u1", "role": "user"}


class _KB(TagsMixin, VersioningMixin, FactsMixin):
    """The real writers and the real ``update_fact``; *saved* says whether the row takes the change."""

    def __init__(self, saved: bool = True) -> None:
        server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=server)
        self.redis_client.hset("fact:%s" % _FACT, mapping={"content": "text", "metadata": json.dumps(_META)})
        self.redis_client.sadd("tag:old", _FACT)
        self._aio = fakeredis.aioredis.FakeRedis(server=server)
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self.vector_store = None
        self.ensure_initialized = self._schedule_bm25_refresh = MagicMock()
        self._durable_update_or_adopt = AsyncMock(return_value=saved)

    def redis(self):
        return self._aio


@pytest.fixture(autouse=True)
def _search_update_fails(monkeypatch) -> None:
    """The first step after the save fails."""
    monkeypatch.setattr("knowledge.facts.sync_fact_quarantine", AsyncMock(side_effect=ConnectionError("down")))


def _tagged(kb: _KB, tag: str) -> bool:
    return bool(kb.redis_client.sismember("tag:%s" % tag, _FACT))


_TAG_CALLS = {
    "add": lambda kb: kb.add_tags_to_fact(_FACT, ["new"]),
    "remove": lambda kb: kb.remove_tags_from_fact(_FACT, ["old"]),
    "rename": lambda kb: kb.rename_tag("old", "new"),
    "delete-everywhere": lambda kb: kb.delete_tag_globally("old"),
    "merge": lambda kb: kb.merge_tags(["old"], "new"),
}
#: Whether the fact is listed under (old, new) once the change is saved.
_LISTED = {
    "add": (True, True),
    "remove": (False, False),
    "rename": (False, True),
    "delete-everywhere": (False, False),
    "merge": (False, True),
}


@pytest.mark.parametrize("call", list(_TAG_CALLS))
async def test_a_saved_tag_change_succeeds_and_is_indexed(call) -> None:
    kb = _KB()

    answer = await _TAG_CALLS[call](kb)

    assert answer.get("status") == "success" or answer.get("success") is True
    assert answer["search_stale"] is True and answer["message"].endswith(_BEHIND)
    assert (_tagged(kb, "old"), _tagged(kb, "new")) == _LISTED[call]


@pytest.mark.parametrize("call", list(_TAG_CALLS))
async def test_a_tag_change_that_is_not_saved_fails_and_indexes_nothing(call) -> None:
    kb = _KB(saved=False)

    answer = await _TAG_CALLS[call](kb)

    assert answer.get("status") == "error" or answer.get("success") is False
    assert (_tagged(kb, "old"), _tagged(kb, "new")) == (True, False)


async def test_a_saved_share_counts_and_says_search_is_behind() -> None:
    answer = await _KB().share_facts([_FACT], ["u2"], "u1", _OWNER)

    assert (answer["shared_count"], answer["errors"]) == (1, [])
    [warned] = answer["warnings"]
    assert warned["fact_id"] == _FACT
    assert warned["warning"].startswith("The change is saved, but search may still apply the previous access.")


async def test_a_share_that_is_not_saved_is_an_error() -> None:
    answer = await _KB(saved=False).share_facts([_FACT], ["u2"], "u1", _OWNER)

    assert answer == {"shared_count": 0, "errors": [{"fact_id": _FACT, "error": "Fact sharing failed"}]}


@pytest.mark.parametrize("saved, status", [(True, 200), (False, 500)], ids=["saved", "not-saved"])
def test_the_route_that_adds_a_tag_answers_by_what_was_saved(monkeypatch, saved, status) -> None:
    async def _kb(*_args, **_kwargs):
        return _KB(saved=saved)

    monkeypatch.setattr(tag_routes, "get_or_create_knowledge_base", _kb)
    app = FastAPI()
    app.include_router(tag_routes.router)
    app.dependency_overrides[check_admin_permission] = lambda: True

    response = TestClient(app).post("/fact/%s/tags" % _FACT, json={"tags": ["new"]})

    assert response.status_code == status
    if saved:
        assert response.json()["message"] == _BEHIND and sorted(response.json()["tags"]) == ["new", "old"]


async def test_an_unshare_saved_with_search_behind_still_orphans_cached_results(monkeypatch) -> None:
    kb = MagicMock()
    kb.update_fact = AsyncMock(return_value={"status": "error", "message": _BEHIND, "search_stale": True})
    bumped = MagicMock()
    for name, value in (
        ("get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        ("extract_user_context_from_request", MagicMock(return_value=("u1", None, None))),
        ("_authorize_share_write", AsyncMock(return_value=dict(_META))),
        ("_unshare_fact_by_entity", AsyncMock(return_value=dict(_META))),
        ("bump_acl_epoch", bumped),
    ):
        monkeypatch.setattr(collaboration, name, value)

    with pytest.raises(HTTPException) as answer:
        await collaboration.unshare_knowledge(_FACT, "u2", MagicMock(), {}, entity_type="user")

    assert (answer.value.status_code, answer.value.detail) == (500, _BEHIND)
    bumped.assert_called_once()


def _searchable(kb: _KB, monkeypatch, *, written: bool) -> _KB:
    """*kb* with a search copy whose write answers *written*, and no other step that fails."""
    monkeypatch.setattr("knowledge.facts.sync_fact_quarantine", AsyncMock())
    kb.vector_store = MagicMock()
    kb._sync_fact_metadata_in_chromadb = AsyncMock(return_value=written)
    kb._revectorize_fact = AsyncMock(return_value=written)
    return kb


@pytest.mark.parametrize("written", [False, True], ids=["not-written", "written"])
async def test_a_tag_change_says_when_the_vector_rows_were_not_written(monkeypatch, written) -> None:
    kb = _searchable(_KB(), monkeypatch, written=written)

    answer = await kb.add_tags_to_fact(_FACT, ["new"])

    assert (answer["status"], answer.get("search_stale", False)) == ("success", not written)
    assert _tagged(kb, "new")


@pytest.mark.parametrize("written", [False, True], ids=["no-vector", "vector"])
async def test_a_revert_says_when_the_fact_is_left_without_a_vector(monkeypatch, written) -> None:
    kb = _searchable(_KB(), monkeypatch, written=written)
    kb._refresh_content_hash = AsyncMock()
    kb.get_version = AsyncMock(return_value={"status": "success", "version": {"content": "an earlier text"}})
    kb.create_version = AsyncMock()

    answer = await kb.revert_to_version(_FACT, 1)

    assert (answer["status"], answer["search_stale"]) == ("success", not written)
    assert ("search has not been updated" in answer["message"]) is not written


@pytest.mark.parametrize("vector", [None, [0.1]], ids=["empty-embedding", "write-refused"])
async def test_a_revectorize_that_writes_nothing_says_so(monkeypatch, vector) -> None:
    kb = _KB()
    space = MagicMock(model="m")
    monkeypatch.setattr("knowledge.facts.current_space", AsyncMock(return_value=space))
    monkeypatch.setattr("knowledge.facts.delete_fact_vector", AsyncMock())
    monkeypatch.setattr("knowledge.facts.embed_in_windows", AsyncMock(return_value=vector))
    kb._write_vector = AsyncMock(return_value=False)
    kb._record_failed_vectorization = AsyncMock()

    assert await kb._revectorize_fact(_FACT, "text", {}) is False


@pytest.mark.parametrize("call", ["rename", "delete-everywhere", "merge"])
async def test_a_fact_that_fails_leaves_the_ones_before_it_listed_rightly(monkeypatch, call) -> None:
    kb = _searchable(_KB(), monkeypatch, written=True)
    other = "22222222-2222-2222-2222-222222222222"
    kb.redis_client.hset("fact:%s" % other, mapping={"content": "text", "metadata": json.dumps(_META)})
    kb.redis_client.sadd("tag:old", other)
    kb._durable_update_or_adopt = AsyncMock(side_effect=[True, False])

    await _TAG_CALLS[call](kb)

    for fact_id in (_FACT, other):
        held = json.loads(kb.redis_client.hget("fact:%s" % fact_id, "metadata"))["tags"]
        for tag in ("old", "new"):
            assert bool(kb.redis_client.sismember("tag:%s" % tag, fact_id)) is (tag in held), (fact_id, tag)


@pytest.mark.parametrize("approve", [True, False], ids=["approve", "reject"])
def test_a_verification_saved_with_search_behind_is_not_an_error(monkeypatch, approve) -> None:
    kb = MagicMock()
    kb.update_fact = AsyncMock(return_value={"status": "error", "message": _BEHIND, "search_stale": True})
    monkeypatch.setattr(verification, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
    app = FastAPI()
    app.include_router(verification.router)
    app.dependency_overrides[check_admin_permission] = lambda: True

    response = TestClient(app).post("/verification/%s/%s" % (_FACT, "approve" if approve else "reject"), json={})

    assert (response.status_code, response.json()["message"]) == (200, _BEHIND)


class _RouteKB(_KB):
    """``_KB`` with the id lookup and key scan the composed knowledge base provides."""

    async def _get_fact_ids_by_tags(self, tags, match_all=True):
        sets = [{m.decode() for m in self.redis_client.smembers("tag:%s" % tag)} for tag in tags]
        return {"success": True, "fact_ids": set.intersection(*sets) if match_all else set.union(*sets)}

    async def _scan_redis_keys_async(self, pattern):
        return self.redis_client.keys(pattern)


def _tag_client(monkeypatch) -> TestClient:
    async def _kb(*_args, **_kwargs):
        return _RouteKB()

    monkeypatch.setattr(tag_routes, "get_or_create_knowledge_base", _kb)
    app = FastAPI()
    app.include_router(tag_routes.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


def test_the_tags_of_a_fact_are_answered(monkeypatch) -> None:
    response = _tag_client(monkeypatch).get("/fact/%s/tags" % _FACT)

    assert (response.status_code, response.json()["tags"]) == (200, ["old"])


def test_the_tag_search_takes_what_its_route_passes(monkeypatch) -> None:
    client = _tag_client(monkeypatch)

    found = client.post("/tags/search", json={"tags": ["old"], "limit": 1}).json()
    past = client.post("/tags/search", json={"tags": ["old"], "offset": 1}).json()
    elsewhere = client.post("/tags/search", json={"tags": ["old"], "category": "none"}).json()

    assert (found["total_count"], [fact["id"] for fact in found["facts"]]) == (1, [_FACT])
    assert (past["total_count"], past["facts"]) == (1, [])
    assert (elsewhere["total_count"], elsewhere["facts"]) == (0, [])


def test_the_tag_list_takes_what_its_route_passes(monkeypatch) -> None:
    client = _tag_client(monkeypatch)

    listed = client.get("/tags", params={"prefix": "ol", "limit": 1}).json()
    none = client.get("/tags", params={"prefix": "zz"}).json()

    assert (listed["total_count"], listed["tags"]) == (1, [{"tag": "old", "fact_count": 1}])
    assert (none["total_count"], none["tags"]) == (0, [])


@pytest.mark.parametrize(
    "embedding, written, behind",
    [([0.1], False, True), ([], True, True), ([0.1], True, False)],
    ids=["write-refused", "empty-embedding", "written"],
)
async def test_a_text_stored_over_a_fact_says_when_it_is_left_without_a_vector(
    monkeypatch, embedding, written, behind
) -> None:
    monkeypatch.setattr("knowledge.facts.current_space", AsyncMock(return_value=MagicMock(model="m")))
    monkeypatch.setattr("knowledge.facts.embed_in_windows", AsyncMock(return_value=embedding))
    with StoringFakeKB(vector_store=MagicMock()).rows_patched() as kb:
        await kb.store_fact("the first text", fact_id=_FACT)
        kb._vectorize_fact_in_chromadb = FactsMixin._vectorize_fact_in_chromadb.__get__(kb)
        kb._write_vector = AsyncMock(return_value=written)
        kb._record_failed_vectorization = kb._mark_vectorization_succeeded = AsyncMock()

        answer = await kb.store_fact("the text that replaces it", fact_id=_FACT)

    assert (answer["status"], answer.get("search_stale", False)) == ("success", behind)
    assert kb.rows[_FACT]["content"] == "the text that replaces it"
    kb.vector_store.delete.assert_called_once_with(_FACT)  # the old vector went first
