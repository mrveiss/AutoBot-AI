# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every session-keyed Redis writer honours the delete tombstone; a failed drop never serves or refills (#23333).

Each writer gets a contrast pair on fakeredis: a write that comes after a delete leaves nothing behind (the
asyncio.Event gate holds the writer between its read and its write while the delete runs), and a normal write lands.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis
import pytest

from autobot_shared.ssot_constants import REDIS_KEY
from chat_history import conversation_tombstone as tomb
from chat_history import rolling_summary as rs
from chat_history.cache import CacheMixin
from chat_history.session import SessionMixin
from chat_history.session_token_tracker import _TOKEN_TRACKER_KEY_PREFIX, SessionTokenTracker, token_tracker_key
from chat_workflow.conversation import ConversationHandlerMixin

SESSION = "s1"
SESSION_KEY = f"chat:session:{SESSION}"
HISTORY = [{"user": "hi", "assistant": "hello"}]


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def sync(server):
    return fakeredis.FakeRedis(server=server, decode_responses=True)


@pytest.fixture
def aio(server):
    return fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)


async def _delete_while_writer_waits(sync, write) -> None:
    """Hold *write* at the gate, run the delete (tombstone then drop), then release it."""
    gate = asyncio.Event()

    async def writer():
        await gate.wait()
        await write()

    task = asyncio.create_task(writer())
    await asyncio.sleep(0)  # the writer has read its data and is parked at the gate
    assert await tomb.mark_deleted(sync, SESSION)
    assert await tomb.drop_session_cache(sync, SESSION)
    gate.set()
    await task


# --- chat:session:{id} (cache.py _async_cache_session) ---------------------------------------------------------


@pytest.mark.asyncio
async def test_session_cache_write_after_a_delete_leaves_no_key(sync):
    mixin = CacheMixin()
    mixin.redis_client = sync
    await _delete_while_writer_waits(sync, lambda: mixin._async_cache_session(SESSION_KEY, {"messages": []}))
    assert sync.get(SESSION_KEY) is None


@pytest.mark.asyncio
async def test_session_cache_write_with_no_delete_lands(sync):
    mixin = CacheMixin()
    mixin.redis_client = sync
    await mixin._async_cache_session(SESSION_KEY, {"messages": []})
    assert json.loads(sync.get(SESSION_KEY)) == {"messages": []}


# --- chat:recent member (session.py _update_redis_cache_on_save) -----------------------------------------------


def _session_mixin(sync):
    mixin = SessionMixin.__new__(SessionMixin)
    mixin.redis_client = sync
    mixin._async_cache_session = AsyncMock()
    return mixin


@pytest.mark.asyncio
async def test_recent_member_is_not_re_added_after_a_delete(sync):
    mixin = _session_mixin(sync)
    await _delete_while_writer_waits(sync, lambda: mixin._update_redis_cache_on_save(SESSION, {}))
    assert sync.zscore(REDIS_KEY.CHAT_RECENT, SESSION) is None


@pytest.mark.asyncio
async def test_recent_member_with_no_delete_is_added(sync):
    await _session_mixin(sync)._update_redis_cache_on_save(SESSION, {})
    assert sync.zscore(REDIS_KEY.CHAT_RECENT, SESSION) is not None


# --- chat:tokens:{id} and the summarization marker (session_token_tracker.py) ---------------------------------


def _tracker(aio):
    tracker = SessionTokenTracker()
    tracker.redis = aio
    return tracker


@pytest.mark.asyncio
async def test_token_counters_are_not_recreated_after_a_delete(sync, aio):
    tracker = _tracker(aio)
    await _delete_while_writer_waits(sync, lambda: tracker.add_message_tokens(SESSION, 10, 5))
    assert await aio.exists(f"{_TOKEN_TRACKER_KEY_PREFIX}{SESSION}") == 0


@pytest.mark.asyncio
async def test_token_counters_with_no_delete_are_written(aio):
    await _tracker(aio).add_message_tokens(SESSION, 10, 5)
    assert await aio.hget(f"{_TOKEN_TRACKER_KEY_PREFIX}{SESSION}", "total_tokens") == "15"


@pytest.mark.asyncio
async def test_seed_and_failure_marker_are_refused_after_a_delete(sync, aio):
    tracker = _tracker(aio)

    async def both():
        await tracker.seed_session(SESSION, [3, 4])
        await tracker.mark_summarization_failed(SESSION)

    await _delete_while_writer_waits(sync, both)
    assert await aio.keys("chat:*") == [tomb.tombstone_key(SESSION)]


@pytest.mark.asyncio
async def test_failure_marker_with_no_delete_is_written(aio):
    tracker = _tracker(aio)
    await tracker.mark_summarization_failed(SESSION)
    assert await tracker.summarization_recently_failed(SESSION) is True


# --- chat:rolling_summary:{id} (rolling_summary.py _RefreshLock.store) -----------------------------------------


@pytest.mark.asyncio
async def test_rolling_summary_store_is_refused_after_a_delete(sync, aio):
    lock = rs._RefreshLock(aio, SESSION)
    assert await lock.acquire()
    stored = {}

    async def store():
        stored["ok"] = await lock.store(rs.SummaryEntry(text="late", folded=1))

    await _delete_while_writer_waits(sync, store)
    assert stored["ok"] is False
    assert await aio.exists(lock.summary_key) == 0


@pytest.mark.asyncio
async def test_rolling_summary_store_with_no_delete_lands(aio):
    lock = rs._RefreshLock(aio, SESSION)
    assert await lock.acquire()
    assert await lock.store(rs.SummaryEntry(text="fresh", folded=1)) is True
    assert await aio.exists(lock.summary_key) == 1


# --- a failed drop leaves the stale entry; it is never served or rewritten --------------------------------------


def _handler(aio, projection):
    handler = ConversationHandlerMixin.__new__(ConversationHandlerMixin)
    handler.redis_client = aio
    handler.conversation_history_ttl = 60
    handler._project_from_chat_sessions = AsyncMock(return_value=projection)
    return handler


@pytest.mark.asyncio
async def test_the_leftover_entry_is_never_served_or_refilled_after_a_failed_drop(sync, aio, monkeypatch):
    """Drop failed (stale entry remains), tombstone set: load serves nothing and refill writes nothing."""
    stale = [{"user": "deleted", "assistant": "chat"}]
    key = f"{REDIS_KEY.CHAT_CONVERSATION_PREFIX}{SESSION}"
    await aio.set(key, json.dumps(stale))
    assert await tomb.mark_deleted(sync, SESSION)  # ... and the cache drop that should follow it failed

    refills = []
    monkeypatch.setattr("chat_workflow.conversation.fire_and_forget", lambda coro, name: refills.append(coro))

    unreadable = _handler(aio, None)  # chat_sessions unreadable: the only case that falls back to the cache
    assert await unreadable._try_redis_history(SESSION) is None
    assert await unreadable._load_conversation_history(SESSION) == []

    readable = _handler(aio, HISTORY)  # readable: the projection is served and the stale cache is refilled
    assert await readable._load_conversation_history(SESSION) == HISTORY
    for refill in refills:
        await refill
    assert json.loads(await aio.get(key)) == stale  # neither served nor rewritten


@pytest.mark.asyncio
async def test_without_a_tombstone_the_cache_is_served_and_refilled(aio, monkeypatch):
    key = f"{REDIS_KEY.CHAT_CONVERSATION_PREFIX}{SESSION}"
    await aio.set(key, json.dumps([{"user": "old", "assistant": "entry"}]))
    refills = []
    monkeypatch.setattr("chat_workflow.conversation.fire_and_forget", lambda coro, name: refills.append(coro))

    assert await _handler(aio, None)._try_redis_history(SESSION) == [{"user": "old", "assistant": "entry"}]
    assert await _handler(aio, HISTORY)._load_conversation_history(SESSION) == HISTORY
    for refill in refills:
        await refill
    assert json.loads(await aio.get(key)) == HISTORY


# --- the delete drops the chat's token counters, and only that chat's ---------------------------------------------


@pytest.mark.asyncio
async def test_delete_drops_the_deleted_chats_token_counters_and_spares_the_others(sync):
    deleted, other = token_tracker_key("gone"), token_tracker_key("other")
    sync.hset(deleted, "total_tokens", 15)
    sync.hset(other, "total_tokens", 7)
    assert await tomb.drop_session_cache(sync, "gone") is True
    assert sync.exists(deleted) == 0
    assert sync.hget(other, "total_tokens") == "7"


@pytest.mark.asyncio
async def test_a_failed_token_drop_is_retried_then_surfaced_like_the_other_keys(monkeypatch):
    monkeypatch.setattr(tomb, "CACHE_DROP_ATTEMPTS", 2)
    redis = MagicMock()
    redis.delete.side_effect = ConnectionError("down")
    assert await tomb.drop_session_cache(redis, SESSION) is False
    assert redis.delete.call_count == 2
    assert token_tracker_key(SESSION) in redis.delete.call_args.args


# --- one database for every guarded writer and the tombstone (WATCH cannot span databases) ------------------------


@pytest.mark.asyncio
async def test_every_guarded_writers_client_and_the_tombstone_resolve_through_one_named_database(monkeypatch):
    import inspect

    from chat_history import base, session_token_tracker
    from chat_workflow import manager as workflow_manager

    requested = []

    def sync_client(async_client=False, database="main", decode_responses=None):
        requested.append(("sync", database))

    async def async_client(database="main", decode_responses=None):
        requested.append(("async", database))

    monkeypatch.setattr(tomb, "get_redis_client", sync_client)
    monkeypatch.setattr(tomb, "get_async_redis_client", async_client)

    holder = base.ChatHistoryBase.__new__(base.ChatHistoryBase)  # the manager's client: tombstone write + 3 writers
    holder.use_redis = True
    holder._init_redis()
    await SessionTokenTracker()._ensure_redis()  # tokens (add, seed), summary marker, tokens drop's reader
    await workflow_manager.ChatWorkflowManager.__new__(workflow_manager.ChatWorkflowManager)._init_redis_client()
    await rs.current_summary(SESSION)  # the rolling-summary store's client

    assert len(requested) == 4
    assert {database for _kind, database in requested} == {tomb.CHAT_REDIS_DATABASE}
    for module in (base, session_token_tracker, rs, workflow_manager):  # no second, literal route to a client
        source = inspect.getsource(module)
        assert "get_redis_client(" not in source and "get_async_redis_client(" not in source, module.__name__
