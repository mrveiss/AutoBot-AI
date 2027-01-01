# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A saved change is what the next load returns when the write of the Redis copy fails (#24448).

The failures are raised inside redis-py's own transaction, so its error handling runs: a timeout
there reaches the caller as a ``WatchError``, which the write point reports as "not written".
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace

import fakeredis
import fakeredis.aioredis
import pytest
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from chat_history import cache as cache_module
from chat_history import conversation_tombstone as tomb
from chat_history.cache import CacheMixin
from chat_history.deduplication import DeduplicationMixin
from chat_history.file_io import FileIOMixin
from chat_history.messages import MessagesMixin
from chat_history.security import SecurityMixin
from chat_history.session import SessionMixin
from chat_history.session_listing import SessionListingMixin
from chat_history.session_token_tracker import token_tracker_key
from chat_workflow.conversation import ConversationHandlerMixin

SESSION = "s1"
SESSION_KEY = f"chat:session:{SESSION}"
FAILURES = [ResponseError("OOM command not allowed"), RedisTimeoutError("timed out")]


class _Manager(
    SessionMixin, CacheMixin, SessionListingMixin, MessagesMixin, SecurityMixin, FileIOMixin, DeduplicationMixin
):
    def __init__(self, chats_directory: str, redis_client):
        self._chats_directory = chats_directory
        self.redis_client = redis_client
        self.encryption_enabled = False
        self.max_messages = 10000
        self.max_session_files = 1000
        self._counter_lock = threading.Lock()
        self._session_save_counter = 0
        self.memory_graph = None
        self.memory_graph_enabled = False

    def _get_chats_directory(self) -> str:
        return self._chats_directory

    async def _init_memory_graph(self) -> None:
        return None

    async def _cleanup_old_session_files(self) -> None:
        return None


@pytest.fixture
def real():
    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def manager(tmp_path, real):
    return _Manager(str(tmp_path), real)


async def _append(manager, text: str, stamp: str) -> None:
    message = {"sender": "user", "text": text, "timestamp": stamp}
    await manager.save_session(SESSION, messages=[message], append=True)


def _fail_transactions(patch, client, error: Exception) -> None:
    """Every MULTI/EXEC of *client*'s pipelines raises *error*; plain commands still work."""

    def fail(*_args, **_kwargs):
        raise error

    patch.setattr(type(client.pipeline()), "_execute_transaction", fail)


async def _texts(manager) -> list:
    return [message["text"] for message in await manager.load_session(SESSION)]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", FAILURES, ids=["write-raises", "write-times-out"])
async def test_the_next_load_returns_a_change_whose_cache_write_failed(manager, real, monkeypatch, error):
    await _append(manager, "first", "t1")
    assert real.get(SESSION_KEY), "the older copy exists"
    real.hset(token_tracker_key(SESSION), "total_tokens", 5)

    with monkeypatch.context() as patch:
        _fail_transactions(patch, real, error)
        await _append(manager, "second", "t2")

    assert real.get(SESSION_KEY) is None
    assert await _texts(manager) == ["first", "second"]
    assert real.exists(token_tracker_key(SESSION)), "only the history copy is removed from a live chat"


@pytest.mark.asyncio
async def test_a_failed_removal_is_logged_and_the_save_still_succeeds(manager, real, monkeypatch, caplog):
    await _append(manager, "first", "t1")

    def refuse(*_keys):
        raise ConnectionError("redis down")

    with monkeypatch.context() as patch, caplog.at_level(logging.ERROR):
        _fail_transactions(patch, real, FAILURES[0])
        patch.setattr(real, "delete", refuse)
        await _append(manager, "second", "t2")

    assert any(f"Cache for session {SESSION} not cleared" in r.getMessage() for r in caplog.records)
    stored = await manager.get_session(SESSION)
    assert [message["text"] for message in stored["messages"]] == ["first", "second"]


@pytest.mark.asyncio
async def test_a_history_refill_that_timed_out_in_the_transaction_drops_the_entry(monkeypatch, caplog):
    redis = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = redis
    handler.conversation_history_ttl = 60
    key = handler._get_conversation_key(SESSION)
    await redis.set(key, "[]")

    async def time_out(*_args, **_kwargs):
        raise RedisTimeoutError("timed out")

    monkeypatch.setattr(type(redis.pipeline()), "_execute_transaction", time_out)
    with caplog.at_level(logging.INFO):
        await handler._save_conversation_history(SESSION, [{"user": "hi", "assistant": "hello"}])

    assert await redis.get(key) is None
    assert not await redis.exists(tomb.tombstone_key(SESSION)), "the chat was not deleted"
    assert any("not cached" in r.getMessage() for r in caplog.records), "reported as not written, not as raised"


@pytest.mark.asyncio
async def test_a_save_cancelled_at_the_cache_write_still_drops_the_older_copy(manager, real, monkeypatch):
    await _append(manager, "first", "t1")
    entered, release = threading.Event(), threading.Event()

    def hang(*_args):
        entered.set()
        release.wait(10)
        return False

    monkeypatch.setattr(cache_module, "run_unless_deleted_sync", hang)
    save = asyncio.create_task(_append(manager, "second", "t2"))
    assert await asyncio.to_thread(entered.wait, 10), "the save reached the cache write"
    save.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await save
    finally:
        release.set()

    assert real.get(SESSION_KEY) is None
    assert await _texts(manager) == ["first", "second"]


@pytest.mark.asyncio
async def test_the_older_copy_of_a_live_chat_is_dropped_with_one_try(real, monkeypatch):
    calls = []

    def refuse(*keys):
        calls.append(keys)
        raise ConnectionError("redis down")

    monkeypatch.setattr(real, "delete", refuse)

    assert await tomb.drop_session_cache(real, SESSION, history_copy_only=True) is False
    assert calls == [(SESSION_KEY,)]


@pytest.mark.asyncio
async def test_a_hanging_removal_is_given_up_after_the_redis_time_limit(real, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(real, "delete", lambda *_keys: release.wait(10))
    monkeypatch.setattr(tomb, "config", SimpleNamespace(timeout=SimpleNamespace(redis_op=0.05)))

    try:
        removed = await asyncio.wait_for(tomb.drop_session_cache(real, SESSION, history_copy_only=True), 5)
    finally:
        release.set()

    assert removed is False


@pytest.mark.asyncio
async def test_a_cancel_raised_after_the_file_was_replaced_drops_the_older_copy(manager, real, monkeypatch):
    await _append(manager, "first", "t1")
    write = manager._write_session_to_storage

    async def write_then_cancel(*args, **kwargs):
        await write(*args, **kwargs)
        raise asyncio.CancelledError

    monkeypatch.setattr(manager, "_write_session_to_storage", write_then_cancel)
    with pytest.raises(asyncio.CancelledError):
        await _append(manager, "second", "t2")

    assert real.get(SESSION_KEY) is None
    assert await _texts(manager) == ["first", "second"]
