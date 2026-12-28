# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ChatWorkflowManager holds a real async client, so history cache reads and deletes work (#23287)."""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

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

    async def accessor():
        return redis

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_workflow.manager.get_chat_async_redis", accessor):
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
    async def boom():
        raise ConnectionError("redis down")

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_workflow.manager.get_chat_async_redis", boom), caplog.at_level(logging.WARNING):
        await manager._init_redis_client()
    assert manager.redis_client is None
    assert any("redis down" in r.getMessage() and r.levelno >= logging.WARNING for r in caplog.records)


@pytest.mark.asyncio
async def test_the_real_accessor_yields_a_client_with_get():
    """Through the real get_async_redis_client; the un-awaited form stored a coroutine with no .get."""
    redis = _fake_redis()
    connection_manager = MagicMock()
    connection_manager.get_async_client = AsyncMock(return_value=redis)

    async def accessor(database="main", decode_responses=None):
        """The real get_async_redis_client body, bound to this module's name for it (a stub may own the real one)."""
        return await connection_manager.get_async_client(database, decode_responses)

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_history.conversation_tombstone.get_async_redis_client", accessor):
        await manager._init_redis_client()
    await redis.set("k", "v")
    assert await manager.redis_client.get("k") == "v"


class _NoGet:
    """A client that answers the tombstone check (no tombstone) but has no ``.get``."""

    async def exists(self, *_args):
        return 0


@pytest.mark.asyncio
async def test_a_get_failure_is_logged_with_its_error_on_load(caplog):
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = _NoGet()
    handler._project_from_chat_sessions = AsyncMock(return_value=None)
    with caplog.at_level(logging.WARNING):
        assert await handler._load_conversation_history("s1") == []
    assert any(
        r.levelno >= logging.ERROR
        and "Failed to load conversation history" in r.getMessage()
        and "attribute 'get'" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_a_get_failure_during_cache_comparison_is_logged_with_its_error(caplog):
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = object()
    handler._project_from_chat_sessions = AsyncMock(return_value=HISTORY)
    with caplog.at_level(logging.WARNING):
        assert await handler._load_conversation_history("s1") == HISTORY
    assert any(
        r.levelno >= logging.WARNING
        and "cache comparison failed" in r.getMessage()
        and "AttributeError" in r.getMessage()
        for r in caplog.records
    )


# --- the cache is published only after chat_sessions committed the turn (#23287) ---------------------------------


def _turn_handler(redis, durable):
    """A handler whose durable write is *durable* and whose cache write is the real Redis refill."""
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = redis
    handler.conversation_history_ttl = 60
    handler._persist_workflow_messages = durable

    async def cache_write(session_id, _session, message, llm_response, model=None):
        await handler._save_conversation_history(session_id, [{"user": message, "assistant": llm_response}])

    handler._persist_conversation = AsyncMock(side_effect=cache_write)
    return handler


@pytest.mark.asyncio
async def test_turn_failed_durable_write_publishes_no_cache_entry():
    redis = _fake_redis()
    durable = AsyncMock(side_effect=OSError("chat_sessions unwritable"))
    handler = _turn_handler(redis, durable)
    assert await handler._persist_turn("s1", object(), "q", "uncommitted reply", "m", [], []) is None
    assert await redis.get(handler._get_conversation_key("s1")) is None
    handler._persist_conversation.assert_not_awaited()
    assert durable.await_args.kwargs["raise_on_failure"] is True


@pytest.mark.asyncio
async def test_turn_committed_durable_write_publishes_the_cache_entry():
    redis = _fake_redis()
    handler = _turn_handler(redis, AsyncMock(return_value="proof"))
    assert await handler._persist_turn("s1", object(), "q", "committed reply", "m", [], []) == "proof"
    cached = json.loads(await redis.get(handler._get_conversation_key("s1")))
    assert cached == [{"user": "q", "assistant": "committed reply"}]


@pytest.mark.asyncio
async def test_writer_raises_only_when_asked_and_logs_either_way(caplog):
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_history.ChatHistoryManager", side_effect=OSError("down")), caplog.at_level(logging.ERROR):
        assert await manager._persist_workflow_messages("s1", [], []) is None
        with pytest.raises(OSError):
            await manager._persist_workflow_messages("s1", [], [], raise_on_failure=True)
    assert sum("Failed to persist WorkflowMessages" in r.getMessage() for r in caplog.records) == 2


@pytest.mark.asyncio
async def test_interpretation_caches_only_after_the_chat_session_save():
    from chat_workflow.llm_handler import LLMHandlerMixin

    results = {}
    for saved in (False, True):
        handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
        handler._get_interpretation_from_llm = AsyncMock(return_value="kernel 6.1")
        handler._save_to_chat_history = AsyncMock(return_value=saved)
        handler._persist_to_conversation_history = AsyncMock()
        with patch("chat_workflow.llm_handler.provide_config_manager"):
            await handler.interpret_terminal_command("uname", "", "", 0, "s1")
        results[saved] = handler._persist_to_conversation_history.await_count
    assert results == {False: 0, True: 1}
