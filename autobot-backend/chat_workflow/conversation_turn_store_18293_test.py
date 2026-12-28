# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLM context is a projection of chat_sessions; the transcript store is read-only (#18293).

Every test runs from a ``tmp_path`` working directory -- where the retired writer
resolved its relative ``data/conversation_transcripts`` path -- with the SSOT
location (``config.path.legacy_transcripts_dir``) pointed at that same directory,
so "no file was written" is checked against the exact place the old code wrote to.
"""

import asyncio
import json
from typing import Any, Dict, List
from unittest.mock import AsyncMock

import pytest

import chat_history
from autobot_shared.ssot_config import config
from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_workflow.conversation import ConversationHandlerMixin
from chat_workflow.models import WorkflowSession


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


SESSION = "sess-18293"


class _Handler(ConversationHandlerMixin):
    def __init__(self, redis_client=None) -> None:
        self.redis_client = redis_client
        self.conversation_history_ttl = 60


def _fake_chat_history(monkeypatch, messages: List[Dict[str, Any]] | Exception) -> None:
    class _Fake:
        async def load_session(self, session_id: str):
            if isinstance(messages, Exception):
                raise messages
            return list(messages)

    monkeypatch.setattr(chat_history, "ChatHistoryManager", _Fake)


def _write_legacy(root, exchanges: List[Dict[str, str]]):
    directory = legacy_conversation_transcripts_dir()
    assert directory == (root / "data" / "conversation_transcripts").resolve()
    directory.mkdir(parents=True)
    path = directory / f"{SESSION}.json"
    path.write_text(json.dumps({"session_id": SESSION, "messages": exchanges}), encoding="utf-8")
    return path


def _bytes(path) -> bytes:
    return path.read_bytes()


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config.path, "legacy_transcripts_dir", str(tmp_path / "data" / "conversation_transcripts"))


@pytest.mark.asyncio
async def test_context_is_projected_from_chat_sessions(monkeypatch, tmp_path) -> None:
    _write_legacy(tmp_path, [{"user": "old", "assistant": "stale"}])
    _fake_chat_history(
        monkeypatch,
        [{"sender": "user", "text": "hi"}, {"sender": "assistant", "text": "hello", "messageType": "response"}],
    )

    assert await _Handler()._load_conversation_history(SESSION) == [{"user": "hi", "assistant": "hello"}]


@pytest.mark.asyncio
async def test_a_session_with_turns_only_in_a_legacy_file_gets_no_context(monkeypatch, tmp_path) -> None:
    """Ownership of a legacy file cannot be proven, so it is never served as context."""
    path = _write_legacy(tmp_path, [{"user": "old q", "assistant": "old a"}])
    before = _bytes(path)
    _fake_chat_history(monkeypatch, [])

    assert await _Handler()._load_conversation_history(SESSION) == []
    assert _bytes(path) == before


@pytest.mark.asyncio
async def test_an_unreadable_chat_session_does_not_fall_back_to_the_legacy_file(monkeypatch, tmp_path) -> None:
    _write_legacy(tmp_path, [{"user": "old q", "assistant": "old a"}])
    _fake_chat_history(monkeypatch, PermissionError("denied"))

    assert await _Handler()._load_conversation_history(SESSION) == []


@pytest.mark.asyncio
async def test_a_short_stale_cache_never_wins_over_chat_sessions(monkeypatch) -> None:
    """#21847: the durable projection is authoritative; the cache is refreshed from it."""
    redis = AsyncMock()
    redis.get.return_value = json.dumps([{"user": "c", "assistant": "d"}])
    msgs: List[Dict[str, Any]] = []
    for i in range(3):
        msgs += [
            {"sender": "user", "text": f"q{i}"},
            {"sender": "assistant", "text": f"a{i}", "messageType": "response"},
        ]
    _fake_chat_history(monkeypatch, msgs)

    history = await _Handler(redis)._load_conversation_history(SESSION)

    assert [h["user"] for h in history] == ["q0", "q1", "q2"]
    await asyncio.sleep(0)  # let the fire-and-forget cache refill run
    redis.set.assert_called()


@pytest.mark.asyncio
async def test_a_cache_that_already_equals_the_projection_is_not_rewritten(monkeypatch) -> None:
    """#21847: no Redis write per turn when nothing changed."""
    redis = AsyncMock()
    redis.get.return_value = json.dumps([{"user": "q", "assistant": "a"}])
    _fake_chat_history(
        monkeypatch, [{"sender": "user", "text": "q"}, {"sender": "assistant", "text": "a", "messageType": "response"}]
    )

    await _Handler(redis)._load_conversation_history(SESSION)
    await asyncio.sleep(0)

    redis.set.assert_not_called()


@pytest.mark.asyncio
async def test_the_cache_serves_only_when_chat_sessions_is_unreadable(monkeypatch) -> None:
    redis = AsyncMock()
    redis.get.return_value = json.dumps([{"user": "c", "assistant": "d"}])
    _fake_chat_history(monkeypatch, PermissionError("denied"))

    assert await _Handler(redis)._load_conversation_history(SESSION) == [{"user": "c", "assistant": "d"}]


@pytest.mark.asyncio
async def test_an_empty_session_writes_nothing_into_the_cache(monkeypatch, tmp_path) -> None:
    _write_legacy(tmp_path, [{"user": "old q", "assistant": "old a"}])
    _fake_chat_history(monkeypatch, [])
    redis = AsyncMock()
    redis.get.return_value = None

    await _Handler(redis)._load_conversation_history(SESSION)

    redis.set.assert_not_called()


@pytest.mark.asyncio
async def test_persisting_a_turn_writes_no_transcript_file(tmp_path) -> None:
    redis = AsyncMock()
    session = WorkflowSession(session_id=SESSION, workflow=None, conversation_history=[])

    await _Handler(redis)._persist_conversation(SESSION, session, "q", "a")

    assert not (tmp_path / "data").exists()
    assert session.conversation_history == [{"user": "q", "assistant": "a"}]
    key, value = redis.set.call_args.args
    assert key == f"chat:conversation:{SESSION}" and json.loads(value) == [{"user": "q", "assistant": "a"}]


def test_the_transcript_writer_is_gone() -> None:
    for name in ("_append_to_transcript", "_write_transcript_atomic", "_get_transcript_path", "_load_transcript"):
        assert not hasattr(ConversationHandlerMixin, name), name
