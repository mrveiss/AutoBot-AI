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
from auth_middleware import check_admin_permission
from knowledge.fact_sharing import FactSharingMixin
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from knowledge.tags import TagsMixin

_FACT = "11111111-1111-1111-1111-111111111111"
_META = {"owner_id": "u1", "visibility": "private", "tags": ["old"]}
_BEHIND = "Saved; search has not been updated yet."


class _KB(TagsMixin, FactSharingMixin, FactsMixin):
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
    answer = await _KB().share_facts([_FACT], shared_with=["u2"], shared_by="u1")

    assert (answer["shared_count"], answer["errors"]) == (1, [])
    assert (answer["search_stale"], answer["message"]) == (True, _BEHIND)


async def test_a_share_that_is_not_saved_is_an_error() -> None:
    answer = await _KB(saved=False).share_facts([_FACT], shared_with=["u2"], shared_by="u1")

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
