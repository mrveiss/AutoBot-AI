# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``GET /tags`` against the real ``TagsMixin.list_all_tags`` (#24297). Only Redis is a stand-in."""

from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api import knowledge_tags
from knowledge.bulk import BulkOperationsMixin
from knowledge.tags import TagsMixin


class _TaggedKB(TagsMixin):
    def __init__(self):
        server = fakeredis.FakeServer()
        self.redis_client = fakeredis.FakeRedis(server=server, decode_responses=True)
        self.async_client = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
        for tag, facts in {"security": 3, "secret": 1, "ops": 2}.items():
            self.redis_client.sadd(f"tag:{tag}", *[f"f{n}" for n in range(facts)])

    def redis(self):
        return self.async_client


async def _route(kb, limit=100, prefix=None):
    with patch.object(knowledge_tags, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await knowledge_tags.list_all_tags(admin_check=True, limit=limit, prefix=prefix, req=MagicMock())


@pytest.mark.asyncio
async def test_the_route_applies_prefix_and_limit_and_counts_every_match():
    answer = await _route(_TaggedKB(), limit=1, prefix="SEC")

    assert answer["tags"] == [{"tag": "security", "fact_count": 3}]
    assert answer["total_count"] == 2


@pytest.mark.asyncio
async def test_a_call_without_arguments_lists_every_tag():
    """The MCP server's and the cleanup's call."""
    answer = await _TaggedKB().list_all_tags()

    assert (answer["status"], answer["total_count"]) == ("success", 3)
    assert [tag["tag"] for tag in answer["tags"]] == ["security", "ops", "secret"]


def _scan_fails(kb):
    kb.async_client.scan_iter = MagicMock(side_effect=ConnectionError("gone"))


def _count_fails(kb):
    kb.redis_client.scard = MagicMock(side_effect=ConnectionError("gone"))


@pytest.mark.asyncio
@pytest.mark.parametrize("break_redis", [_scan_fails, _count_fails])
async def test_a_failed_read_is_an_error_and_not_an_empty_list(break_redis):
    kb = _TaggedKB()
    break_redis(kb)

    with pytest.raises(HTTPException) as failed:
        await _route(kb)

    assert (failed.value.status_code, failed.value.detail) == (500, "Failed to list tags")


@pytest.mark.asyncio
async def test_cleanup_does_not_read_a_failed_listing_as_no_orphaned_tags():
    kb = _TaggedKB()
    _scan_fails(kb)

    with pytest.raises(RuntimeError, match="Tag listing failed"):
        await BulkOperationsMixin._find_orphaned_tags(kb)
