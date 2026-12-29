# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failing cache comparison never discards the durable history projection (#21847)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chat_workflow.conversation import ConversationHandlerMixin
from testkit.background_tasks import finish_background_tasks


@pytest.fixture(autouse=True)
def _plain_cache_write(monkeypatch):
    """These tests fake ``redis.set``; the tombstone-aware write point (#23333) has its own tests."""

    async def plain(redis, _session_id, key, value, ttl):
        await redis.set(key, value, ex=ttl)
        return True

    async def not_deleted(*_args):
        return False

    monkeypatch.setattr("chat_workflow.conversation._write_history_cache", plain)
    monkeypatch.setattr("chat_workflow.conversation.is_deleted", not_deleted)


HISTORY = [{"user": "hi", "assistant": "hello"}]


def _handler(cached) -> ConversationHandlerMixin:
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = MagicMock()
    handler._project_from_chat_sessions = AsyncMock(return_value=HISTORY)
    handler._try_redis_history = (
        AsyncMock(side_effect=cached) if isinstance(cached, Exception) else AsyncMock(return_value=cached)
    )
    handler._save_conversation_history = AsyncMock()
    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError("redis down"), ValueError("invalid cached json")])
async def test_a_cache_failure_returns_the_projection(failure):
    assert await _handler(failure)._load_conversation_history("s1") == HISTORY


@pytest.mark.asyncio
async def test_an_unequal_cache_is_refilled_and_an_equal_one_is_left():
    with patch("chat_workflow.conversation.fire_and_forget") as fire:
        assert await _handler([])._load_conversation_history("s1") == HISTORY
        assert fire.call_count == 1
        fire.reset_mock()
        assert await _handler(HISTORY)._load_conversation_history("s1") == HISTORY
        assert fire.call_count == 0


class _FakeRedis:
    """In-memory Redis whose SET can hang (a timed-out write), and optionally its DELETE too."""

    def __init__(self, store, hang_set=False, hang_delete=False):
        self.store, self.hang_set, self.hang_delete = store, hang_set, hang_delete

    async def set(self, key, value, ex=None):
        if self.hang_set:
            await asyncio.sleep(60)
        self.store[key] = value

    async def delete(self, key):
        if self.hang_delete:
            await asyncio.sleep(60)
        self.store.pop(key, None)

    async def get(self, key):
        return self.store.get(key)


def _real_handler(redis, durable):
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = redis
    handler.conversation_history_ttl = 60
    handler._project_from_chat_sessions = AsyncMock(return_value=durable)
    return handler


@pytest.mark.asyncio
async def test_a_timed_out_cache_write_never_leaves_the_old_history_readable(monkeypatch):
    """#20921: the pre-write entry is dropped; even with the durable store unreadable it is not served."""
    monkeypatch.setattr("chat_workflow.conversation.config.timeout.redis_op", 0.01, raising=False)
    old, new = [{"user": "a", "assistant": "b"}], HISTORY
    store = {"chat:conversation:s1": json.dumps(old)}
    handler = _real_handler(_FakeRedis(store, hang_set=True), new)
    await handler._save_conversation_history("s1", new)
    assert await handler._try_redis_history("s1") is None
    handler._project_from_chat_sessions = AsyncMock(return_value=None)
    assert await handler._load_conversation_history("s1") == []
    handler._project_from_chat_sessions = AsyncMock(return_value=new)
    assert await handler._load_conversation_history("s1") == new
    await finish_background_tasks()  # the stale cache started a refill; its own time limits end it


@pytest.mark.asyncio
async def test_a_successful_cache_write_is_read_back(monkeypatch):
    monkeypatch.setattr("chat_workflow.conversation.config.timeout.redis_op", 0.5, raising=False)
    store = {"chat:conversation:s1": json.dumps([{"user": "a", "assistant": "b"}])}
    handler = _real_handler(_FakeRedis(store), HISTORY)
    await handler._save_conversation_history("s1", HISTORY)
    assert await handler._try_redis_history("s1") == HISTORY


@pytest.mark.asyncio
async def test_a_failed_invalidation_still_loads_the_durable_history(monkeypatch):
    monkeypatch.setattr("chat_workflow.conversation.config.timeout.redis_op", 0.01, raising=False)
    store = {"chat:conversation:s1": json.dumps([{"user": "a", "assistant": "b"}])}
    handler = _real_handler(_FakeRedis(store, hang_set=True, hang_delete=True), HISTORY)
    await handler._save_conversation_history("s1", HISTORY)
    assert await handler._load_conversation_history("s1") == HISTORY
    await finish_background_tasks()  # the stale cache started a refill; its own time limits end it
