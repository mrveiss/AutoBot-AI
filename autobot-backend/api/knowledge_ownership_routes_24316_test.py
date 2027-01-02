# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The three ownership routes, and the orphan repair, get their knowledge base as it is really got (#24316).

Every stand-in has the real function's signature, so a call that does not fit it fails here.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import pytest
from fastapi import HTTPException

import knowledge_factory
from api import knowledge_ownership as routes
from api.schemas_knowledge import KnowledgeMyFactsResponse, KnowledgeSharedWithMeResponse
from autobot_shared.ssot_config import config
from knowledge.ownership import KnowledgeOwnership
from services.orphan_repair_types import REPAIRERS
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_FACTS = {
    "f1": {"owner_id": "u1"},
    "f2": {"owner_id": "u1", "collection": config.research_quarantine_collection},
    "f3": {"owner_id": "u1", "superseded_pending": "True"},
    "s1": {"owner_id": "u2"},
    "s2": {"owner_id": "u2", "superseded_pending": "True"},
}


def _kb(owned=("f1", "f2", "f3"), shared=("s1", "s2")):
    redis = fakeredis.FakeRedis(decode_responses=True)
    redis.sadd("user:kb:facts:u1", *owned)
    redis.sadd("user:kb:shared:u1", *shared)
    kb = MagicMock(update_fact=AsyncMock(return_value={"status": "success"}))
    kb.ownership_manager = KnowledgeOwnership(redis)
    kb.get_fact = lambda fact_id: {
        "fact_id": fact_id,
        "content": fact_id,
        "metadata": json.loads(json.dumps(_FACTS[fact_id])),
        "timestamp": "",
    }
    return kb


def _knowledge(kb):
    return patch.object(routes, "get_or_create_knowledge_base", autospec=True, return_value=kb)


def _signed_in(user={"user_id": "u1", "role": "admin"}):
    return patch.object(routes, "resolve_human_user", autospec=True, return_value=user)


async def _mine(include_shared=True, limit=50, offset=0):
    return await routes.get_my_facts(MagicMock(), limit=limit, offset=offset, include_shared=include_shared, _={})


async def _shared():
    return await routes.get_shared_facts(MagicMock(), limit=50, offset=0, _={})


async def _visibility():
    body = SimpleNamespace(visibility="private")
    return await routes.update_fact_visibility("f1", body, MagicMock(), _={})


@pytest.mark.asyncio
async def test_my_facts_lists_what_may_be_listed():
    with _knowledge(_kb()), _signed_in():
        answer = KnowledgeMyFactsResponse(**await _mine())

    assert [fact["fact_id"] for fact in answer.facts] == ["f1", "s1"]
    assert (answer.user_id, answer.owned_count, answer.shared_count, answer.total_returned) == ("u1", 1, 1, 2)
    assert answer.total == 5  # what the two indexes hold


@pytest.mark.asyncio
async def test_own_and_shared_entries_are_paged_as_one_list():
    kb = _kb(owned=("f1", "s1"), shared=("s1", "x1", "x2", "x3"))
    plain = dict.fromkeys(("f1", "s1", "x1", "x2", "x3"), {"owner_id": "u1"})

    with _knowledge(kb), _signed_in(), patch.dict(_FACTS, plain):
        pages = [await _mine(limit=2, offset=offset) for offset in (0, 2, 4)]

    assert [[fact["fact_id"] for fact in page["facts"]] for page in pages] == [["f1", "s1"], ["x1", "x2"], ["x3"]]
    assert [page["total"] for page in pages] == [5, 5, 5]


@pytest.mark.asyncio
async def test_shared_with_me_lists_what_may_be_listed():
    with _knowledge(_kb()), _signed_in():
        answer = KnowledgeSharedWithMeResponse(**await _shared())

    assert [(fact["fact_id"], fact["owner_id"]) for fact in answer.facts] == [("s1", "u2")]


@pytest.mark.asyncio
async def test_visibility_change_works_through_the_real_signature():
    kb = _kb()

    with _knowledge(kb), _signed_in():
        answer = await _visibility()

    assert answer == {"success": True, "fact_id": "f1", "visibility": "private"}
    # An earlier share does not come back (#24137).
    cleared = {"visibility": "private", "shared_with": [], "group_ids": []}
    kb.update_fact.assert_awaited_once_with(fact_id="f1", metadata=cleared)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_mine, _shared, _visibility])
async def test_without_a_signed_in_person_the_routes_answer_401(call):
    with _knowledge(_kb()), _signed_in(None), pytest.raises(HTTPException) as refused:
        await call()

    assert refused.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_mine, _shared, _visibility])
async def test_without_a_knowledge_base_the_routes_answer_503(call):
    with _knowledge(None), _signed_in(), pytest.raises(HTTPException) as refused:
        await call()

    assert refused.value.status_code == 503


def _factory(kb):
    return patch.object(knowledge_factory, "get_knowledge_base_async", autospec=True, return_value=kb)


@pytest.mark.asyncio
async def test_the_registered_repairer_gets_its_knowledge_base():
    kb = MagicMock()
    kb.get_all_facts = AsyncMock(return_value=[])

    with _factory(kb):
        assert await REPAIRERS["knowledge_fact"].find_orphans(MagicMock(), 5) == []

    kb.get_all_facts.assert_awaited_once_with(limit=5)


@pytest.mark.asyncio
async def test_the_registered_repairer_fails_when_there_is_no_knowledge_base():
    with _factory(None), pytest.raises(RuntimeError, match="unavailable"):
        await REPAIRERS["knowledge_fact"].find_orphans(MagicMock(), 5)
