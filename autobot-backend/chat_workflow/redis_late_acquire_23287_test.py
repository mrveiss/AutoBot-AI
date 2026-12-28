# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A None Redis client at init is retried on use, so the conversation cache is not off for the process (#23287)."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

import fakeredis
import fakeredis.aioredis
import pytest

from chat_workflow import conversation
from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.manager import ChatWorkflowManager

HISTORY = [{"user": "hi", "assistant": "hello"}]


def _fake_redis():
    return fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


class _Accessor:
    """Stands in for get_chat_async_redis: None while Redis is down, the client once it is back."""

    def __init__(self, client=None):
        self.client = client
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        return self.client


def _handler():
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = None
    handler.conversation_history_ttl = 60
    return handler


@pytest.mark.asyncio
async def test_init_with_none_logs_a_warning_not_the_success_line(caplog):
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    with patch("chat_workflow.manager.get_chat_async_redis", _Accessor(None)), caplog.at_level(logging.INFO):
        await manager._init_redis_client()
    assert manager.redis_client is None
    assert any(r.levelno == logging.WARNING and "Redis unavailable at init" in r.getMessage() for r in caplog.records)
    assert not any("Redis client initialized" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_none_at_init_is_retried_and_the_cache_is_used_once_redis_returns():
    redis = _fake_redis()
    accessor = _Accessor(None)
    handler = _handler()
    with patch("chat_workflow.conversation.get_chat_async_redis", accessor):
        await handler._save_conversation_history("s1", HISTORY)  # Redis still down: skipped, no error
        assert handler.redis_client is None
        accessor.client = redis  # Redis comes back, and the retry window has passed
        handler._redis_retry_at = 0.0
        await handler._save_conversation_history("s1", HISTORY)
        assert handler.redis_client is redis
        assert json.loads(await redis.get(handler._get_conversation_key("s1"))) == HISTORY
        assert await handler._try_redis_history("s1") == HISTORY


@pytest.mark.asyncio
async def test_a_held_client_is_never_re_acquired():
    redis = _fake_redis()
    accessor = _Accessor(None)
    handler = _handler()
    handler.redis_client = redis
    with patch("chat_workflow.conversation.get_chat_async_redis", accessor):
        assert await handler._chat_redis() is redis
        await handler._try_redis_history("s1")
    assert accessor.calls == 0


@pytest.mark.asyncio
async def test_a_second_call_inside_the_window_skips_the_accessor():
    accessor = _Accessor(None)
    handler = _handler()
    with patch("chat_workflow.conversation.get_chat_async_redis", accessor):
        assert await handler._chat_redis() is None
        assert await handler._chat_redis() is None
        assert await handler._try_redis_history("s1") is None
    assert accessor.calls == 1


@pytest.mark.asyncio
async def test_a_call_after_the_window_re_acquires(monkeypatch):
    accessor = _Accessor(None)
    handler = _handler()
    clock = iter([100.0, 100.0 + conversation.REDIS_REACQUIRE_INTERVAL_S + 1])
    monkeypatch.setattr(conversation, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    with patch("chat_workflow.conversation.get_chat_async_redis", accessor):
        assert await handler._chat_redis() is None
        accessor.client = _fake_redis()
        assert await handler._chat_redis() is accessor.client
    assert accessor.calls == 2


@pytest.mark.asyncio
async def test_with_redis_disabled_many_calls_make_one_accessor_call():
    accessor = _Accessor(None)  # disabled: the shared accessor answers None every time
    handler = _handler()
    with patch("chat_workflow.conversation.get_chat_async_redis", accessor):
        for _ in range(10):
            await handler._try_redis_history("s1")
            await handler._save_conversation_history("s1", HISTORY)
    assert accessor.calls == 1
