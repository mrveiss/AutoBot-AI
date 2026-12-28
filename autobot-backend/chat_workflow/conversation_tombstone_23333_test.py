# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A deleted chat's conversation cache cannot be republished by a refill that read before the delete (#23333)."""

from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

from chat_history import conversation_tombstone as tomb
from chat_workflow.conversation import ConversationHandlerMixin

HISTORY = [{"user": "hi", "assistant": "hello"}]
SESSION = "s1"


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def handler(server):
    h = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    h.redis_client = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    h.conversation_history_ttl = 60
    return h


async def _refill_after(handler, read_done: asyncio.Event, gate: asyncio.Event) -> None:
    """The background refill: it READS the history, waits for the gate, then WRITES (the race window)."""
    history = list(HISTORY)
    read_done.set()
    await gate.wait()
    await handler._save_conversation_history(SESSION, history)


@pytest.mark.asyncio
async def test_a_refill_that_read_before_a_delete_leaves_no_entry(handler, server):
    read_done, gate = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(_refill_after(handler, read_done, gate))
    await read_done.wait()
    sync = fakeredis.FakeRedis(server=server)
    assert await tomb.mark_deleted(sync, SESSION)  # delete: tombstone first, then the drop
    assert await tomb.drop_session_cache(sync, SESSION)
    gate.set()
    await task
    assert await handler.redis_client.get(handler._get_conversation_key(SESSION)) is None


@pytest.mark.asyncio
async def test_a_refill_with_no_delete_publishes(handler):
    read_done, gate = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(_refill_after(handler, read_done, gate))
    await read_done.wait()
    gate.set()
    await task
    cached = await handler.redis_client.get(handler._get_conversation_key(SESSION))
    assert json.loads(cached) == HISTORY


@pytest.mark.asyncio
async def test_the_tombstone_carries_the_configured_ttl(server):
    sync = fakeredis.FakeRedis(server=server)
    await tomb.mark_deleted(sync, SESSION)
    assert 0 < sync.ttl(tomb.tombstone_key(SESSION)) <= tomb.TOMBSTONE_TTL


@pytest.mark.asyncio
async def test_a_marker_written_between_check_and_write_aborts_the_write(server, monkeypatch):
    redis = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    other = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    real_exists = type(redis.pipeline()).exists

    async def exists_then_delete_wins(self, *a, **k):
        found = await real_exists(self, *a, **k)
        await other.set(tomb.tombstone_key(SESSION), "1")  # the delete lands after the check, before EXEC
        return found

    monkeypatch.setattr(type(redis.pipeline()), "exists", exists_then_delete_wins)
    assert await tomb.set_unless_deleted(redis, SESSION, "k", "v", 60) is False
    assert await redis.get("k") is None


@pytest.mark.asyncio
async def test_a_failed_drop_is_retried_then_surfaced(monkeypatch, caplog):
    monkeypatch.setattr(tomb, "CACHE_DROP_ATTEMPTS", 3)
    sync = MagicMock()
    sync.delete.side_effect = ConnectionError("redis down")
    with caplog.at_level(logging.ERROR):
        assert await tomb.drop_session_cache(sync, SESSION) is False
    assert sync.delete.call_count == 3
    assert any("not cleared after 3 tries" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_drop_that_succeeds_on_retry_or_first_try_reports_clean(monkeypatch):
    monkeypatch.setattr(tomb, "CACHE_DROP_ATTEMPTS", 3)
    flaky = MagicMock()
    flaky.delete.side_effect = [ConnectionError("blip"), 1]
    assert await tomb.drop_session_cache(flaky, SESSION) is True
    assert flaky.delete.call_count == 2
    clean = MagicMock()
    assert await tomb.drop_session_cache(clean, SESSION) is True
    assert clean.delete.call_count == 1
