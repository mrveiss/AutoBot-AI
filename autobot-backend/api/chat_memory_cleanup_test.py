# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat deletes its verbatim turns and past questions (#23894).

Turns and questions are written through the real stores and removed through the real delete
route; only the Chroma collections are in memory and Redis is a set of tombstones.
"""

import asyncio
import json
import sys
import threading
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest
from fastapi import HTTPException

import api.chat_sessions as chat_sessions
import memory.essential_story as story_module
import memory.trajectory_store as trajectory_module
import memory.verbatim_store as verbatim_module
from api import chat_memory_cleanup, conversation_delete_audit, data_storage
from api.chat_memory_cleanup import CHAT_KEPT, purge_chat_memory
from api.schemas_chat import SessionDeleteData
from autobot_shared import redis_client
from autobot_shared.scoping import Principal
from autobot_shared.time_utils import utc_timestamp
from chat_history import conversation_tombstone
from chat_history import session_lease as lease_mod
from chat_history.session_lease_20862_test import _Manager
from eval import live_turn
from knowledge import acl_epoch, retrieval_invalidation
from tasks.memory_tasks import _async_compact_snapshot, _async_write_verbatim
from testkit.redis_standin import hand_out
from tests.fixtures.paged_collection import PagedCollection
from tests.helpers._audit_double import AuditDouble, unwritable_attempt
from utils import chroma_paging

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
OTHER = "7b2e1c7a-3d4e-4f50-8b12-2c3d4e5f6071"
OLD = "2020-01-01T00:00:00+00:00"
_HELD_FOR_MS = 60_000
_REAL_SESSION_CLEANUP = chat_sessions._perform_all_session_cleanup  # ``world`` replaces it
_STORY_REDIS = None  # set by ``stories``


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
    trail = AuditDouble()  # the rows of the data storage route (#21988)
    monkeypatch.setattr("services.audit.audit.record_committed", trail.record)
    monkeypatch.setattr(conversation_delete_audit, "request_actor", AsyncMock(return_value="admin-1"))
    monkeypatch.setattr(conversation_delete_audit, "_mark_attachments", AsyncMock(return_value=[]))  # tested apart
    return SimpleNamespace(
        verbatim=verbatim, questions=questions, manager=manager, chats=chats, tombstones=tombstones, trail=trail
    )


async def _chat(world, session_id: str) -> None:
    """A stored chat with one saved turn and one saved question."""
    await world.manager.save_session(session_id, messages=[{"sender": "user", "text": "hi", "timestamp": "t"}])
    await _async_write_verbatim(session_id, 0, "user", "my secret", utc_timestamp(), "alice")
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


async def _delete(session_id: str, reason: str = "owner_match") -> dict:
    response = await chat_sessions.delete_session.__wrapped__(
        session_id,
        MagicMock(),
        ownership={"authorized": True, "reason": reason},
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
    await _async_write_verbatim(SID, 0, "user", "left over", utc_timestamp(), "alice")

    with pytest.raises(Exception, match="not found"):
        await _delete(SID)

    assert _sessions_left(world) == ([SID], [])


@pytest.mark.asyncio
async def test_a_turn_saved_while_the_chat_is_deleted_is_swept(world, monkeypatch):
    await _chat(world, SID)
    delete = chat_sessions.delete_session_or_refer

    async def delete_while_a_turn_lands(manager, session_id, requested_by):
        await _async_write_verbatim(session_id, 1, "assistant", "late", utc_timestamp(), "alice")
        await delete(manager, session_id, requested_by)

    monkeypatch.setattr(chat_sessions, "delete_session_or_refer", delete_while_a_turn_lands)

    data = await _delete(SID)

    assert _sessions_left(world) == ([], [])
    assert data["memory_cleanup"]["verbatim_turns_deleted"] == 2


@pytest.mark.asyncio
async def test_a_turn_saved_after_the_delete_leaves_nothing(world):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))  # what delete_session writes

    await _async_write_verbatim(SID, 0, "user", "late", utc_timestamp(), "alice")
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
    assert world.trail.results == ["attempted", "success"]
    assert world.trail.details[1]["memory_cleanup"] == result["memory_cleanup"]
    assert "my secret" not in str([event.to_dict() for event in world.trail.events])


@pytest.mark.asyncio
async def test_the_data_storage_route_removes_no_memory_when_the_attempt_cannot_be_recorded(world):
    await _chat(world, SID)
    world.trail.written = unwritable_attempt

    with pytest.raises(HTTPException) as refused:
        await data_storage.delete_conversation(SID, MagicMock(), None)

    assert refused.value.status_code == 503 and world.trail.results == ["attempted"]
    assert _sessions_left(world) == ([SID], [SID])


@pytest.mark.asyncio
async def test_a_memory_store_that_stops_the_data_storage_delete_is_on_its_outcome_row(world, monkeypatch):
    await _chat(world, SID)
    monkeypatch.setattr(world.verbatim, "delete_session", AsyncMock(side_effect=RuntimeError("my secret")))

    with pytest.raises(HTTPException) as refused:
        await data_storage.delete_conversation(SID, MagicMock(), None)

    assert refused.value.status_code == 503 and (world.chats / f"{SID}_chat.json").exists()
    assert world.trail.results == ["attempted", "error"]
    assert world.trail.events[1].metadata["failure"] == "memory_not_deleted"
    cleanup = world.trail.details[1]["memory_cleanup"]  # the other store was cleared, and the row says so
    assert cleanup["past_questions_deleted"] == 1 and cleanup["verbatim_error"]
    assert "my secret" not in str(cleanup)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [asyncio.CancelledError, RuntimeError])
async def test_a_delete_that_stops_after_the_files_are_gone_records_what_was_removed(world, monkeypatch, stop):
    await _chat(world, SID)
    monkeypatch.setattr(conversation_delete_audit, "purge_memory_after_delete", AsyncMock(side_effect=stop()))

    with pytest.raises((asyncio.CancelledError, HTTPException, RuntimeError)):
        await data_storage.delete_conversation(SID, MagicMock(), None)

    assert world.trail.results == ["attempted", "error"]
    assert world.trail.events[1].metadata["failure"] == stop.__name__
    done = world.trail.details[1]
    assert f"{SID}_chat.json" in done["files_deleted"]
    assert done["memory_cleanup"]["verbatim_turns_deleted"] == done["memory_cleanup"]["past_questions_deleted"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("cancelled_in", "turns"), [(1, 1), (2, 2)], ids=["first pass", "sweep"])
async def test_memory_removed_before_a_cancel_is_on_the_outcome_row(world, monkeypatch, cancelled_in, turns):
    """The verbatim turns are gone when the cancel comes, and the past questions are being removed."""
    await _chat(world, SID)
    started, release, passes = asyncio.Event(), asyncio.Event(), []
    real = world.questions.delete_session

    async def _slow(session_id):
        passes.append(session_id)
        if len(passes) == cancelled_in:
            started.set()
            await release.wait()
        removed = await real(session_id)
        if len(passes) == 1:
            await _async_write_verbatim(SID, 1, "assistant", "late", utc_timestamp(), "alice")  # for the sweep
        return removed

    monkeypatch.setattr(world.questions, "delete_session", _slow)
    delete = asyncio.create_task(data_storage.delete_conversation(SID, MagicMock(), None))
    await asyncio.wait_for(started.wait(), 5)
    delete.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await delete
    assert world.trail.results == ["attempted", "error"]
    cleanup = world.trail.details[1]["memory_cleanup"]
    assert (cleanup["verbatim_turns_deleted"], cleanup["past_questions_deleted"]) == (turns, 1)


@pytest.mark.asyncio
async def test_a_memory_store_that_never_answers_is_reported_and_does_not_hold_the_other(world, monkeypatch):
    await _chat(world, SID)
    monkeypatch.setattr(chat_memory_cleanup, "STORE_DELETE_LIMIT_S", 0.5)
    monkeypatch.setattr(world.verbatim, "delete_session", lambda _session_id: asyncio.Event().wait())
    result = await asyncio.wait_for(purge_chat_memory(SID), 5)
    assert result["verbatim_error"] == "it is not known whether the verbatim turns were deleted"
    assert (result["past_questions_deleted"], result["past_questions_error"]) == (1, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(("held_in", "answer"), [(1, pytest.raises(HTTPException, match="known")), (2, nullcontext())])
async def test_a_delete_that_goes_on_past_its_limit_is_recorded_as_unknown(world, monkeypatch, held_in, answer):
    """The stores delete in a thread, which the limit cannot stop: the rows may still go after the answer."""
    await _chat(world, SID)
    release, passes, real = threading.Event(), [], world.verbatim.delete_session

    async def _held(session_id):
        passes.append(session_id)
        return await (asyncio.to_thread(release.wait, 5) if len(passes) == held_in else real(session_id))

    monkeypatch.setattr(chat_memory_cleanup, "STORE_DELETE_LIMIT_S", 0.5)
    monkeypatch.setattr(world.verbatim, "delete_session", _held)
    with answer:
        await data_storage.delete_conversation(SID, MagicMock(), None)
    release.set()
    assert world.trail.events[1].metadata["failure"] == "memory_outcome_unknown"


@pytest.mark.asyncio
async def test_a_non_owner_delete_touches_no_memory(world):
    await _chat(world, SID)

    with pytest.raises(HTTPException) as refused:
        await _delete(SID, reason="shared_access")

    assert refused.value.status_code == 403
    assert _sessions_left(world) == ([SID], [SID])


async def _lease_busy(monkeypatch, server) -> None:
    monkeypatch.setattr(lease_mod, "CHAT_LEASE_WAIT_S", 0.2)
    holder = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    await holder.set(lease_mod.CHAT_LEASE_KEY_PREFIX + SID, "another-writer", px=_HELD_FOR_MS)


async def _lease_store_down(monkeypatch, server) -> None:
    monkeypatch.setattr(lease_mod, "CHAT_LEASE_STORE_SILENT_S", 0.1)
    monkeypatch.setattr(lease_mod, "_lease_client", AsyncMock(return_value=None))


@pytest.mark.asyncio
@pytest.mark.parametrize("refuse", [_lease_busy, _lease_store_down])
@pytest.mark.parametrize("route", ["chat", "data_storage"])
async def test_a_refused_delete_leaves_both_stores_untouched(world, monkeypatch, fake_session_lease, refuse, route):
    await _chat(world, SID)
    await refuse(monkeypatch, fake_session_lease)

    with pytest.raises(lease_mod.SessionLeaseError):
        if route == "chat":
            await _delete(SID)
        else:
            await data_storage.delete_conversation(SID, MagicMock(), None)

    assert _sessions_left(world) == ([SID], [SID])
    assert (world.chats / f"{SID}_chat.json").exists()


@pytest.mark.asyncio
async def test_a_chat_file_that_cannot_be_removed_is_not_reported_as_missing(world, monkeypatch):
    await _chat(world, SID)
    monkeypatch.setattr(world.manager, "_delete_session_files", AsyncMock(side_effect=OSError("read-only")))

    with pytest.raises(HTTPException) as refused:
        await _delete(SID)

    assert (refused.value.status_code, refused.value.detail) == (503, CHAT_KEPT)
    assert _sessions_left(world) == ([], [])
    result = await data_storage.delete_conversation(SID, MagicMock(), None)
    assert result["success"] is False and CHAT_KEPT in result["errors"]


@pytest.mark.asyncio
async def test_new_questions_carry_their_session_for_a_where_delete(world):
    await _capture(world, SID)

    assert world.questions._collection.rows[0][1]["session_id"] == SID


def _older_question(row_id: str, session_id: str) -> tuple:
    """A row saved before ``session_id`` was metadata."""
    actions = json.dumps([{"action": "chat_response", "session_id": session_id}])
    return row_id, {"strategy": "chat", "action_sequence_json": actions}, "q"


@pytest.mark.asyncio
async def test_a_row_pushed_over_a_page_boundary_by_another_delete_is_still_removed(world, monkeypatch):
    monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", 2)
    rows = [("a", OTHER), ("b", OTHER), ("mine", SID), ("d", OTHER)]
    collection = PagedCollection([_older_question(*row) for row in rows], is_async=True)
    world.questions._collection = collection
    read, shifted = collection.get, []

    async def get_then_shift(**kwargs):
        page = await read(**kwargs)
        if "strategy" in kwargs["where"] and not shifted:
            shifted.append(collection.rows.pop(0))  # "mine" moves into the page already read
        return page

    collection.get = get_then_shift

    assert await world.questions.delete_session(SID) == 1
    assert [row_id for row_id, *_ in collection.rows] == ["b", "d"]


@pytest.mark.asyncio
async def test_rows_that_keep_changing_are_a_failure_not_a_success(world):
    collection = PagedCollection([_older_question(f"o{i}", OTHER) for i in range(20)], is_async=True)
    world.questions._collection = collection
    read = collection.get

    async def get_then_shrink(**kwargs):
        page = await read(**kwargs)
        if "strategy" in kwargs["where"] and kwargs["offset"] == 0:
            collection.rows.pop(0)
        return page

    collection.get = get_then_shrink

    assert (await purge_chat_memory(SID))["past_questions_error"] is not None


def _deleted_during_the_write(world, monkeypatch, collection) -> None:
    """The tombstone appears after the writer's first check and before its row lands."""
    add = collection.add

    async def delete_then_add(**kwargs):
        world.tombstones.add(conversation_tombstone.tombstone_key(SID))
        await add(**kwargs)

    monkeypatch.setattr(collection, "add", delete_then_add, raising=False)


@pytest.mark.asyncio
async def test_a_write_that_races_the_delete_takes_its_row_back(world, monkeypatch):
    _deleted_during_the_write(world, monkeypatch, world.verbatim._collection)
    _deleted_during_the_write(world, monkeypatch, world.questions._collection)

    assert await _async_write_verbatim(SID, 0, "user", "late", utc_timestamp(), "alice") == ""
    world.tombstones.clear()
    await _async_compact_snapshot(SID, "late snapshot", "alice")
    world.tombstones.clear()
    assert await _capture(world, SID) == ""

    assert _sessions_left(world) == ([], [])


@pytest.mark.asyncio
async def test_an_old_queued_turn_without_a_tombstone_is_written(world):
    """A missing chat file says nothing: a worker may be looking at another directory."""
    assert world.chats.is_dir() and not (world.chats / f"{SID}_chat.json").exists()

    assert await _async_write_verbatim(SID, 0, "user", "queued long ago", OLD, "alice")

    assert _sessions_left(world)[0] == [SID]


@pytest.mark.asyncio
async def test_a_failed_second_pass_is_reported_through_the_chats_alias(world, monkeypatch):
    import api.chat as chat_api

    await _chat(world, SID)
    monkeypatch.setattr(chat_api, "log_request_context", MagicMock())
    delete = chat_sessions.delete_session_or_refer

    async def delete_then_lose_the_store(manager, session_id, requested_by):
        await delete(manager, session_id, requested_by)
        monkeypatch.setattr(verbatim_module, "get_verbatim_store", AsyncMock(side_effect=ConnectionError("down")))

    monkeypatch.setattr(chat_sessions, "delete_session_or_refer", delete_then_lose_the_store)

    response = await chat_api.delete_chat_by_id.__wrapped__(
        SID, {"username": "alice"}, MagicMock(), {"authorized": True, "reason": "owner_match"}
    )

    memory = json.loads(response.body)["data"]["memory_cleanup"]
    assert memory["verbatim_error"] == "the verbatim turns could not be deleted"
    assert memory["verbatim_turns_deleted"] == 1


@pytest.mark.asyncio
async def test_the_eval_purges_its_own_sessions_memory(world, monkeypatch):
    session_id = f"eval-g-{uuid.uuid4().hex}"
    await _chat(world, session_id)
    monkeypatch.setattr("chat_history.ChatHistoryManager", lambda: world.manager)

    await live_turn._delete_history(session_id)

    assert _sessions_left(world) == ([], [])


@pytest.mark.asyncio
async def test_a_redis_failure_in_the_search_index_keeps_the_turns_for_a_retry(world, monkeypatch):
    await _chat(world, SID)
    monkeypatch.setattr(verbatim_module, "_SYMBOLIC_INDEX_ENABLED", True)
    monkeypatch.setattr(redis_client, "get_async_redis_client", AsyncMock(side_effect=ConnectionError("down")))

    result = await purge_chat_memory(SID)

    assert result["verbatim_error"] is not None
    assert _sessions_left(world)[0] == [SID]


class _StoryRedis:
    """The epoch key and the cached stories."""

    def __init__(self) -> None:
        self.data: dict = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, nx=False):
        if not (nx and key in self.data):
            self.data[key] = value

    async def setex(self, key, ttl, value):
        self.data[key] = value


class _KnowledgeBase:
    """The one KB write a chat delete makes; the composed class wraps it the same way (#20958)."""

    @retrieval_invalidation.invalidates_retrieval_caches("session_facts_deleted")
    async def delete_facts_by_session(self, session_id, preserve_important=True):
        return {"deleted_count": 1, "preserved_count": 0, "errors": []}


@pytest.fixture
def stories(monkeypatch) -> list:
    """A story generator over a fake Redis; the returned list holds what the next build renders."""
    redis = _StoryRedis()
    for module in (acl_epoch, retrieval_invalidation):
        hand_out(monkeypatch, redis, module)
    content = ["before the delete"]

    async def _build(_self, _model, principal):
        return f"{content[0]} for {principal.user_id}"

    monkeypatch.setattr(story_module.EssentialStoryGenerator, "_build", _build)
    monkeypatch.setattr(sys.modules[__name__], "_STORY_REDIS", redis)
    return content


async def _story(user_id: str, company_id: str | None = None, groups: tuple = ()) -> str:
    principal = Principal(user_id=user_id, company_id=company_id, group_ids=frozenset(groups))
    # The story imports its factory inside the call; patched only here, so the delete itself sees no client.
    with pytest.MonkeyPatch.context() as patch:
        hand_out(patch, _STORY_REDIS)
        return await story_module.EssentialStoryGenerator().generate("m", principal=principal)


@pytest.mark.asyncio
async def test_a_story_cached_before_a_chat_delete_is_not_served_after_it(world, stories, monkeypatch):
    await _chat(world, SID)
    request = MagicMock()
    request.app.state = SimpleNamespace(knowledge_base=_KnowledgeBase(), context={})
    monkeypatch.setattr(chat_sessions, "_perform_all_session_cleanup", _REAL_SESSION_CLEANUP)
    monkeypatch.setattr(chat_sessions, "dispose_session_transcript", AsyncMock(return_value={}))
    assert await _story("alice") == "before the delete for alice"
    stories[0] = "after the delete"
    assert await _story("alice") == "before the delete for alice", "control: the story is cached"

    await chat_sessions.delete_session.__wrapped__(
        SID, request, ownership={"authorized": True, "reason": "owner_match"}, file_action="delete", file_options=None
    )

    assert await _story("alice") == "after the delete for alice"


@pytest.mark.asyncio
async def test_a_cached_story_is_not_shared_between_users_or_memberships(stories):
    assert await _story("alice", company_id="c1", groups=("g1",)) == "before the delete for alice"
    stories[0] = "rebuilt"

    assert await _story("bob", company_id="c1", groups=("g1",)) == "rebuilt for bob"
    assert await _story("alice", company_id="c2", groups=("g1",)) == "rebuilt for alice"
    assert await _story("alice", company_id="c1") == "rebuilt for alice"
