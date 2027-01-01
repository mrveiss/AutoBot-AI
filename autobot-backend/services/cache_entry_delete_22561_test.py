# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one way a stale entry leaves a vector cache collection (#22561)."""

from unittest.mock import AsyncMock

import pytest

from services.semantic_query_cache import SemanticQueryCache, delete_chroma_entry
from services.topic_retrieval_cache import TopicRetrievalCache


@pytest.mark.asyncio
async def test_exactly_the_named_entry_is_deleted() -> None:
    collection = AsyncMock()

    await delete_chroma_entry(collection, "entry-1")

    collection.delete.assert_awaited_once_with(ids=["entry-1"])


@pytest.mark.asyncio
async def test_a_failed_delete_does_not_stop_the_read_that_found_the_stale_entry() -> None:
    collection = AsyncMock()
    collection.delete.side_effect = RuntimeError("store is away")

    await delete_chroma_entry(collection, "entry-1")

    collection.delete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("cache_class", [SemanticQueryCache, TopicRetrievalCache])
async def test_both_caches_delete_from_their_own_collection(cache_class) -> None:
    cache = cache_class.__new__(cache_class)
    cache._collection = AsyncMock()

    await cache._delete_entry("entry-2")

    cache._collection.delete.assert_awaited_once_with(ids=["entry-2"])
