# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The delete tombstone is retried, surfaced when unwritten, and removed when no delete happened (#23333, #23287)."""

from __future__ import annotations

import logging
import threading

import fakeredis
import pytest

from chat_history import conversation_tombstone as tomb
from chat_history.deduplication import DeduplicationMixin
from chat_history.file_io import FileIOMixin
from chat_history.messages import MessagesMixin
from chat_history.security import SecurityMixin
from chat_history.session import SessionMixin
from chat_history.session_listing import SessionListingMixin

SESSION = "s1"
MARKER = tomb.tombstone_key(SESSION)


class _FlakyRedis:
    """A sync client whose ``set`` fails *failures* times, then delegates to the real fake."""

    def __init__(self, real, failures: int):
        self._real = real
        self.failures = failures
        self.set_calls = 0

    def set(self, *args, **kwargs):
        self.set_calls += 1
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("redis down")
        return self._real.set(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


class _Manager(SessionMixin, SessionListingMixin, MessagesMixin, SecurityMixin, FileIOMixin, DeduplicationMixin):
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


async def _saved(manager):
    await manager.save_session(SESSION, messages=[{"sender": "user", "text": "x", "timestamp": "t0"}])


@pytest.mark.asyncio
async def test_mark_deleted_retries_a_transient_failure(real):
    flaky = _FlakyRedis(real, failures=tomb.CACHE_DROP_ATTEMPTS - 1)
    assert await tomb.mark_deleted(flaky, SESSION) is True
    assert flaky.set_calls == tomb.CACHE_DROP_ATTEMPTS
    assert real.exists(MARKER)


@pytest.mark.asyncio
async def test_mark_deleted_reports_false_after_the_bounded_attempts(real):
    flaky = _FlakyRedis(real, failures=10**6)
    assert await tomb.mark_deleted(flaky, SESSION) is False
    assert flaky.set_calls == tomb.CACHE_DROP_ATTEMPTS


@pytest.mark.asyncio
async def test_clear_deleted_removes_the_marker_and_reports_failure(real):
    real.set(MARKER, "1")
    assert await tomb.clear_deleted(real, SESSION) is True
    assert not real.exists(MARKER)
    assert await tomb.clear_deleted(object(), SESSION) is False, "a client that cannot delete reports False"


@pytest.mark.asyncio
async def test_a_completed_delete_leaves_the_marker(manager, real):
    await _saved(manager)
    assert await manager.delete_session(SESSION) is True
    assert real.exists(MARKER)


@pytest.mark.asyncio
async def test_an_aborted_delete_does_not_leave_the_chat_tombstoned(manager, real):
    await _saved(manager)

    async def abort(*_args):
        raise RuntimeError("lease lost")

    manager._remove_session_under_lease = abort
    assert await manager.delete_session(SESSION) is False
    assert not real.exists(MARKER), "a live chat must keep accepting cache writes"


@pytest.mark.asyncio
async def test_deleting_a_session_that_does_not_exist_leaves_no_marker(manager, real):
    assert await manager.delete_session("never-existed") is False
    assert not real.exists(tomb.tombstone_key("never-existed"))


@pytest.mark.asyncio
async def test_an_unwritten_tombstone_is_reported_not_swallowed(manager, real, tmp_path, caplog):
    await _saved(manager)
    manager.redis_client = _FlakyRedis(real, failures=10**6)
    with caplog.at_level(logging.ERROR):
        assert await manager.delete_session(SESSION) is True
    assert not (tmp_path / f"{SESSION}_chat.json").exists()
    assert any("cache or tombstone not clean" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_an_explicit_create_of_a_deleted_id_clears_its_marker(manager, real):
    real.set(MARKER, "1")
    await manager.create_session(session_id=SESSION)
    assert not real.exists(MARKER)
