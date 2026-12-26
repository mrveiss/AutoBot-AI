# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat deletes its verbatim turns and past questions (#23894).

Turns and questions are written through the real stores and removed through the real delete
route; only the Chroma collections are in memory and Redis is a set of tombstones.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import api.chat_sessions as chat_sessions
import memory.trajectory_store as trajectory_module
import memory.verbatim_store as verbatim_module
from api import data_storage
from api.chat_memory_cleanup import purge_chat_memory
from api.schemas_chat import SessionDeleteData
from chat_history import conversation_tombstone
from chat_history.session_lease_20862_test import _Manager
from tasks.memory_tasks import _async_compact_snapshot, _async_write_verbatim
from tests.fixtures.paged_collection import PagedCollection

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
OTHER = "7b2e1c7a-3d4e-4f50-8b12-2c3d4e5f6071"
WHEN = "2026-12-01T00:00:00+00:00"


def _redis_with(tombstones: set) -> SimpleNamespace:
    async def exists(key):
        return int(key in tombstones)

    return SimpleNamespace(exists=exists)


@pytest.fixture
def world(tmp_path, monkeypatch) -> SimpleNamespace:
    verbatim, questions = verbatim_module.VerbatimStore(), trajectory_module.TrajectoryStore()
    verbatim._collection = PagedCollection(is_async=True)
    questions._collection = PagedCollection(is_async=True)
    monkeypatch.setattr(verbatim_module, "_store", verbatim)
    monkeypatch.setattr(trajectory_module, "_store", questions)
    monkeypatch.setattr(verbatim_module, "_SYMBOLIC_INDEX_ENABLED", False)
    tombstones: set = set()
    monkeypatch.setattr(conversation_tombstone, "get_chat_async_redis", AsyncMock(return_value=_redis_with(tombstones)))

    chats = tmp_path / "chats"
    chats.mkdir()
    manager = _Manager(str(chats))
    manager.get_session_message_count = AsyncMock(return_value=0)
    monkeypatch.setattr(chat_sessions, "get_chat_history_manager", lambda _r: manager)
    monkeypatch.setattr(data_storage, "get_chat_history_manager", lambda _r: manager)
    monkeypatch.setattr(chat_sessions, "_perform_all_session_cleanup", AsyncMock(return_value=({},) * 5))
    for name in ("_emit_session_destroy", "publish_session_deleted"):
        monkeypatch.setattr(chat_sessions, name, AsyncMock())
    for name in ("log_chat_event", "log_request_context", "audit_record", "get_auth_middleware"):
        monkeypatch.setattr(chat_sessions, name, MagicMock())
    return SimpleNamespace(verbatim=verbatim, questions=questions, manager=manager, chats=chats, tombstones=tombstones)


async def _chat(world, session_id: str) -> None:
    """A stored chat with one saved turn and one saved question."""
    await world.manager.save_session(session_id, messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    await _async_write_verbatim(session_id, 0, "user", "my secret", WHEN, "alice")
    await _capture(world, session_id)


async def _capture(world, session_id: str | None) -> str:
    action = {"action": "chat_response"} | ({"session_id": session_id} if session_id else {})
    return await world.questions.capture("my question", [action], "success", 1.0, 0.0, user_id="alice")


def _sessions_left(world) -> tuple[list, list]:
    turns = [meta["session_id"] for _id, meta, *_ in world.verbatim._collection.rows]
    asked = [
        json.loads(meta["action_sequence_json"])[0].get("session_id")
        for _id, meta, *_ in world.questions._collection.rows
    ]
    return turns, asked


async def _delete(session_id: str) -> dict:
    response = await chat_sessions.delete_session.__wrapped__(
        session_id,
        MagicMock(),
        ownership={"authorized": True, "reason": "owner_match"},
        file_action="delete",
        file_options=None,
    )
    return json.loads(response.body)["data"]


@pytest.mark.asyncio
async def test_the_delete_route_removes_this_chats_memory_and_no_other(world):
    await _chat(world, SID)
    await _chat(world, OTHER)
    await _capture(world, None)  # saved before chats were recorded: no session id

    data = await _delete(SID)

    assert _sessions_left(world) == ([OTHER], [OTHER, None])
    expected = {
        "verbatim_turns_deleted": 1,
        "verbatim_error": None,
        "past_questions_deleted": 1,
        "past_questions_error": None,
    }
    assert data["memory_cleanup"] == expected
    assert SessionDeleteData(session_id=SID, deleted=True, memory_cleanup=expected).model_dump()["memory_cleanup"] == (
        expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("store, label", [("verbatim", "verbatim turns"), ("questions", "past questions")])
async def test_a_store_that_fails_keeps_the_chat_and_the_retry_finishes(world, store, label):
    await _chat(world, SID)
    collection = getattr(world, store)._collection
    collection.fail_at_call = len(collection.calls) + 1

    with pytest.raises(HTTPException) as refused:
        await _delete(SID)

    assert refused.value.status_code == 503 and label in refused.value.detail
    assert "Server disconnected" not in refused.value.detail
    assert (world.chats / f"{SID}_chat.json").exists()

    await _delete(SID)

    assert _sessions_left(world) == ([], [])
    assert not (world.chats / f"{SID}_chat.json").exists()


@pytest.mark.asyncio
async def test_an_unreachable_store_is_reported_not_counted_as_clean(world, monkeypatch):
    monkeypatch.setattr(verbatim_module, "get_verbatim_store", AsyncMock(side_effect=ConnectionError("down")))

    result = await purge_chat_memory(SID)

    assert result["verbatim_error"] == "the verbatim turns could not be deleted"
    assert result["past_questions_error"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", ["", None])
async def test_no_session_id_deletes_nothing(world, session_id):
    await _chat(world, SID)

    await purge_chat_memory(session_id)

    assert _sessions_left(world) == ([SID], [SID])


@pytest.mark.asyncio
async def test_a_chat_that_is_not_stored_keeps_its_leftover_memory(world):
    """Memory of chats deleted earlier goes through the approval queue (#17038), not through this route."""
    await _async_write_verbatim(SID, 0, "user", "left over", WHEN, "alice")

    with pytest.raises(Exception, match="not found"):
        await _delete(SID)

    assert _sessions_left(world) == ([SID], [])


@pytest.mark.asyncio
async def test_a_turn_saved_while_the_chat_is_deleted_is_swept(world, monkeypatch):
    await _chat(world, SID)
    delete = chat_sessions.delete_session_or_refer

    async def delete_while_a_turn_lands(manager, session_id, requested_by):
        await _async_write_verbatim(session_id, 1, "assistant", "late", WHEN, "alice")
        await delete(manager, session_id, requested_by)

    monkeypatch.setattr(chat_sessions, "delete_session_or_refer", delete_while_a_turn_lands)

    data = await _delete(SID)

    assert _sessions_left(world) == ([], [])
    assert data["memory_cleanup"]["verbatim_turns_deleted"] == 2


@pytest.mark.asyncio
async def test_a_turn_saved_after_the_delete_leaves_nothing(world):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))  # what delete_session writes

    await _async_write_verbatim(SID, 0, "user", "late", WHEN, "alice")
    await _async_compact_snapshot(SID, "late snapshot", "alice")

    assert await _capture(world, SID) == ""
    assert _sessions_left(world) == ([], [])


@pytest.mark.asyncio
async def test_the_data_storage_route_deletes_and_reports_the_memory(world):
    await _chat(world, SID)

    result = await data_storage.delete_conversation(SID, MagicMock(), None)

    assert result["success"] is True
    assert result["memory_cleanup"]["verbatim_turns_deleted"] == 1
    assert result["memory_cleanup"]["past_questions_deleted"] == 1
    assert _sessions_left(world) == ([], [])


@pytest.mark.asyncio
async def test_a_search_index_that_cannot_be_cleared_keeps_the_turns_for_a_retry(world, monkeypatch):
    await _chat(world, SID)
    monkeypatch.setattr(verbatim_module, "_SYMBOLIC_INDEX_ENABLED", True)
    monkeypatch.setattr(world.verbatim, "_deindex_symbolic", AsyncMock(side_effect=ConnectionError("down")))

    result = await purge_chat_memory(SID)

    assert result["verbatim_error"] is not None
    assert _sessions_left(world)[0] == [SID]
