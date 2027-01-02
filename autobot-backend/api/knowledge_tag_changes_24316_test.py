# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Rename, delete and merge of a tag say what they did not change (#24316).

The routes, ``TagsMixin``, ``work_claims`` and the response models are the real ones; Redis is fakeredis.
"""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import pytest
from fastapi import HTTPException

from api import knowledge_tags
from api.schemas_knowledge import MergeTagsRequest, RenameTagRequest
from api.schemas_knowledge_tags import (
    KnowledgeTagDeleteResponse,
    KnowledgeTagMergeResponse,
    KnowledgeTagRenameResponse,
)
from autobot_shared.content_digest import content_digest
from autobot_shared.coordination import work_claims
from knowledge.fact_claim import BUSY, UNAVAILABLE
from knowledge.tags import TagsMixin
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse


class _KB(TagsMixin):
    def __init__(self):
        self.redis_client = fakeredis.FakeRedis(decode_responses=True)
        for fact_id in ("f1", "f2"):
            self.redis_client.hset(f"fact:{fact_id}", "metadata", json.dumps({"tags": ["old"]}))
            self.redis_client.sadd("tag:old", fact_id)

    async def update_fact(self, fact_id, content=None, metadata=None, touch=True):
        """What ``update_fact`` leaves in Redis: the named fields merged into the stored metadata."""
        stored = json.loads(self.redis_client.hget(f"fact:{fact_id}", "metadata") or "{}")
        self.redis_client.hset(f"fact:{fact_id}", "metadata", json.dumps({**stored, **metadata}))
        return {"status": "success"}


async def _rename():
    request = RenameTagRequest(new_tag="new")
    return await knowledge_tags.rename_tag(tag_name="old", request=request, admin_check=True, req=MagicMock())


async def _delete():
    return await knowledge_tags.delete_tag_globally(tag_name="old", admin_check=True, req=MagicMock())


async def _merge():
    request = MergeTagsRequest(source_tags=["old"], target_tag="new")
    return await knowledge_tags.merge_tags(request=request, admin_check=True, req=MagicMock())


_CHANGES = [
    (_rename, KnowledgeTagRenameResponse),
    (_delete, KnowledgeTagDeleteResponse),
    (_merge, KnowledgeTagMergeResponse),
]


def _knowledge(kb):
    return patch.object(knowledge_tags, "get_or_create_knowledge_base", autospec=True, return_value=kb)


@asynccontextmanager
async def _held(*fact_ids):
    """Another writer holds the claim of each of *fact_ids*."""
    claims = [
        work_claims.work_claim(f"kb:shares/{content_digest(fact_id)}", agent_id="other", intent="test")
        for fact_id in fact_ids
    ]
    for claim in claims:
        await claim.__aenter__()
    try:
        yield
    finally:
        for claim in claims:
            await claim.__aexit__(None, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("change,model", _CHANGES)
async def test_every_entry_held_answers_409(change, model):
    kb = _KB()

    async with _held("f1", "f2"):
        with _knowledge(kb), pytest.raises(HTTPException) as refused:
            await change()

    assert (refused.value.status_code, refused.value.detail) == (409, BUSY)
    assert kb.redis_client.smembers("tag:old") == {"f1", "f2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("change,model", _CHANGES)
async def test_no_claim_store_answers_503(change, model, monkeypatch):
    kb = _KB()
    monkeypatch.setattr(work_claims, "get_async_redis_client", AsyncMock(return_value=None))

    with _knowledge(kb), pytest.raises(HTTPException) as refused:
        await change()

    assert (refused.value.status_code, refused.value.detail) == (503, UNAVAILABLE)
    assert kb.redis_client.smembers("tag:old") == {"f1", "f2"}


@pytest.mark.asyncio
@pytest.mark.parametrize("change,model", _CHANGES)
async def test_part_refused_answers_how_many_were_not_changed(change, model):
    async with _held("f1"):
        with _knowledge(_KB()):
            answer = model(**await change())

    assert (answer.status, answer.affected_count, answer.not_changed_count) == ("partial_success", 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("change,model", _CHANGES)
async def test_none_refused_answers_success(change, model):
    with _knowledge(_KB()):
        answer = model(**await change())

    assert (answer.status, answer.affected_count, answer.not_changed_count) == ("success", 2, 0)
