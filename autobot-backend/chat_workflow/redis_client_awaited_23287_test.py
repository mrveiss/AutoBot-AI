# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ChatWorkflowManager holds a real async client, so history cache reads and deletes work (#23287)."""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import fakeredis
import fakeredis.aioredis
import pytest

from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.manager import ChatWorkflowManager

HISTORY = [{"user": "hi", "assistant": "hello"}]


def _fake_redis():
    return fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


async def _initialised_manager(redis):
    """Run the real _init_redis_client with the accessor returning what the real one does: an awaitable."""

    async def accessor(database="main", decode_responses=None):
        return redis

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_workflow.manager.get_async_redis_client", accessor):
        await manager._init_redis_client()
    return manager


@pytest.mark.asyncio
async def test_init_stores_a_client_not_a_coroutine():
    redis = _fake_redis()
    manager = await _initialised_manager(redis)
    assert manager.redis_client is redis
    assert callable(manager.redis_client.get) and callable(manager.redis_client.delete)


@pytest.mark.asyncio
async def test_history_read_and_delete_go_through_the_client():
    redis = _fake_redis()
    manager = await _initialised_manager(redis)
    key = manager._get_conversation_key("s1")
    await redis.set(key, json.dumps(HISTORY))

    assert await manager._try_redis_history("s1") == HISTORY
    await manager._drop_cached_history("s1")
    assert await redis.get(key) is None
    assert await manager._try_redis_history("s1") is None


@pytest.mark.asyncio
async def test_a_broken_client_is_logged_with_its_error(caplog):
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = object()  # no .delete: what the un-awaited coroutine looked like
    with caplog.at_level(logging.WARNING):
        await handler._drop_cached_history("s1")
    assert any(
        r.levelno >= logging.WARNING
        and "Could not invalidate conversation history cache" in r.getMessage()
        and "AttributeError" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_init_failure_logs_and_leaves_no_client(caplog):
    async def boom(database="main", decode_responses=None):
        raise ConnectionError("redis down")

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_workflow.manager.get_async_redis_client", boom), caplog.at_level(logging.WARNING):
        await manager._init_redis_client()
    assert manager.redis_client is None
    assert any("redis down" in r.getMessage() and r.levelno >= logging.WARNING for r in caplog.records)
