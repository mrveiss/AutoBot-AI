# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One entry's tag routes and the tag search against the real mixins (#24297). Only Redis is a stand-in."""

import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api import knowledge_tags
from api.schemas_knowledge import AddTagsRequest, RemoveTagsRequest, SearchByTagsRequest
from autobot_shared.content_digest import content_digest
from autobot_shared.coordination import work_claims
from autobot_shared.ssot_config import config
from knowledge import fact_stream
from knowledge.fact_claim import BUSY
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.search import SearchMixin
from knowledge.tags import TagsMixin
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_FACT = str(uuid.UUID(int=1))
_MISSING = str(uuid.UUID(int=2))


class _TaggedKB(TagsMixin):
    def __init__(self):
        self.redis_client = fakeredis.FakeRedis(decode_responses=True)
        self.redis_client.hset(f"fact:{_FACT}", "metadata", json.dumps({"tags": ["kept"]}))
        self.redis_client.sadd("tag:kept", _FACT)

    def stored(self):
        return json.loads(self.redis_client.hget(f"fact:{_FACT}", "metadata"))["tags"]

    async def update_fact(self, fact_id, content=None, metadata=None, touch=True):
        """What ``update_fact`` leaves in Redis: the named fields merged into the stored metadata."""
        stored = json.loads(self.redis_client.hget(f"fact:{fact_id}", "metadata") or "{}")
        self.redis_client.hset(f"fact:{fact_id}", "metadata", json.dumps({**stored, **metadata}))
        return {"status": "success"}


async def _call(kb, route, fact_id, **body):
    with patch.object(knowledge_tags, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await route(fact_id=fact_id, admin_check=True, req=MagicMock(), **body)


async def _add(kb, fact_id=_FACT, tags=("new", "kept")):
    return await _call(kb, knowledge_tags.add_tags_to_fact, fact_id, request=AddTagsRequest(tags=list(tags)))


async def _remove(kb, fact_id=_FACT, tags=("kept", "absent")):
    return await _call(kb, knowledge_tags.remove_tags_from_fact, fact_id, request=RemoveTagsRequest(tags=list(tags)))


async def _get(kb, fact_id=_FACT):
    return await _call(kb, knowledge_tags.get_fact_tags, fact_id)


@pytest.mark.asyncio
async def test_adding_counts_only_the_tags_that_were_not_there():
    kb = _TaggedKB()

    answer = await _add(kb)

    assert (answer["status"], answer["tags"], answer["added_count"]) == ("success", ["kept", "new"], 1)
    assert sorted(kb.stored()) == ["kept", "new"]
    assert kb.redis_client.smembers("tag:new") == {_FACT}


@pytest.mark.asyncio
async def test_removing_counts_only_the_tags_that_were_there():
    kb = _TaggedKB()

    answer = await _remove(kb)

    assert (answer["status"], answer["tags"], answer["removed_count"]) == ("success", [], 1)
    assert kb.stored() == []
    assert kb.redis_client.smembers("tag:kept") == set()


@pytest.mark.asyncio
async def test_reading_an_entry_answers_its_tags():
    answer = await _get(_TaggedKB())

    assert (answer["status"], answer["tags"]) == ("success", ["kept"])


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_add, _remove, _get])
async def test_a_missing_entry_is_not_found(call):
    with pytest.raises(HTTPException) as refused:
        await call(_TaggedKB(), fact_id=_MISSING)

    assert (refused.value.status_code, refused.value.detail) == (404, FACT_NOT_FOUND)


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_add, _remove])
async def test_a_change_to_a_held_entry_is_refused(call):
    kb = _TaggedKB()

    async with work_claims.work_claim(f"kb:shares/{content_digest(_FACT)}", agent_id="another-writer", intent="test"):
        with pytest.raises(HTTPException) as refused:
            await call(kb)

    assert (refused.value.status_code, refused.value.detail) == (409, BUSY)
    assert kb.stored() == ["kept"]


@pytest.mark.asyncio
async def test_reading_takes_no_claim():
    async with work_claims.work_claim(f"kb:shares/{content_digest(_FACT)}", agent_id="another-writer", intent="test"):
        answer = await _get(_TaggedKB())

    assert answer["tags"] == ["kept"]


class _SearchableKB(SearchMixin, TagsMixin):
    """``f1``..``f4`` carry ``a``; ``f2`` and ``f4`` carry ``b``; ``f5`` carries only ``b``."""

    def __init__(self):
        server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=server, decode_responses=True)
        self.async_client = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
        self._tag_filter = None
        for fact_id, tags in {"f1": "a", "f2": "ab", "f3": "a", "f4": "ab", "f5": "b"}.items():
            self.put(fact_id, list(tags), category="ops" if fact_id in ("f3", "f4") else "dev")

    def put(self, fact_id, tags, **metadata):
        self.redis_client.hset(f"fact:{fact_id}", mapping={"content": fact_id, "metadata": json.dumps(metadata)})
        for tag in tags:
            self.redis_client.sadd(f"tag:{tag}", fact_id)

    def redis(self):
        return self.async_client

    def redis_ready(self):
        return True


async def _search(kb, **body):
    with patch.object(knowledge_tags, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        request = SearchByTagsRequest(**{"tags": ["a", "b"], **body})
        return await knowledge_tags.search_facts_by_tags(request=request, admin_check=True, req=MagicMock())


def _found(answer):
    return [fact["id"] for fact in answer["facts"]], answer["total_count"]


@pytest.mark.asyncio
async def test_search_match_all_answers_the_entries_with_every_tag():
    answer = await _search(_SearchableKB(), match_all=True)

    assert _found(answer) == (["f2", "f4"], 2)
    assert answer["facts"][0] == {"id": "f2", "content": "f2", "metadata": {"category": "dev"}}


@pytest.mark.asyncio
async def test_search_match_any_answers_the_entries_with_either_tag():
    assert _found(await _search(_SearchableKB())) == (["f1", "f2", "f3", "f4", "f5"], 5)


@pytest.mark.asyncio
async def test_search_filters_by_category():
    assert _found(await _search(_SearchableKB(), category="ops")) == (["f3", "f4"], 2)


@pytest.mark.asyncio
async def test_search_pages_in_id_order_and_counts_every_match():
    kb = _SearchableKB()

    with patch.object(fact_stream, "FACT_SCAN_BATCH_SIZE", 2):
        pages = [_found(await _search(kb, limit=2, offset=offset)) for offset in (0, 2, 4)]

    assert pages == [(["f1", "f2"], 5), (["f3", "f4"], 5), (["f5"], 5)]


@pytest.mark.asyncio
async def test_search_leaves_out_quarantined_entries():
    kb = _SearchableKB()
    kb.put("f0", ["a"], collection=config.research_quarantine_collection)

    assert _found(await _search(kb, limit=1)) == (["f1"], 5)


def _ids_fail(kb):
    return patch.object(kb.async_client, "pipeline", MagicMock(side_effect=ConnectionError("gone")))


def _records_fail(_kb):
    return patch.object(fact_stream, "_read_batch", AsyncMock(side_effect=ConnectionError("gone")))


@pytest.mark.asyncio
@pytest.mark.parametrize("break_store", [_ids_fail, _records_fail])
async def test_a_failed_search_is_an_error_and_not_an_empty_result(break_store):
    kb = _SearchableKB()

    with break_store(kb), pytest.raises(HTTPException) as failed:
        await _search(kb)

    assert (failed.value.status_code, failed.value.detail) == (500, "Failed to search by tags")
