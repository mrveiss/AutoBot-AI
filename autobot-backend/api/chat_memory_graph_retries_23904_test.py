# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat delete that fails part-way leaves nothing it cannot finish or report (#23904)."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

import api.chat_activity_store as activity_store
from api import chat_memory_cleanup
from api import chat_memory_graph_cleanup_23904_test as base
from api import chat_sessions, data_storage
from api.schemas_chat import ActivityCreate
from autobot_memory_graph import entity_upsert
from autobot_memory_graph.chat_provenance import KEPT_FACTS_TTL, kept_key
from autobot_memory_graph.owner_scope import UNSCOPED_ALL_USERS
from chat_history import conversation_tombstone

ALICE, SID, OTHER = base.ALICE, base.SID, base.OTHER
CHAT_KEPT = chat_memory_cleanup.CHAT_KEPT
world, graph = base.world, base.graph  # the fixtures
_chat, _extract, _made, _entities = base._chat, base._extract, base._made, base._entities


async def _response(session_id: str) -> dict:
    response = await chat_sessions.delete_session.__wrapped__(
        session_id,
        MagicMock(),
        ownership={"authorized": True, "reason": "owner_match"},
        file_action="delete",
        file_options=None,
    )
    return json.loads(response.body)


def _fail(graph, command: str, prefix: str) -> None:
    graph.redis_client.failing = lambda name, key: name == command and key.startswith(prefix)


def _edges(graph) -> dict:
    return {key: edge for key, edge in graph.redis_client.hashes.items() if key.startswith("pg:edge:")}


@pytest.mark.parametrize("kept_entities", [False, True], ids=["delete_node", "drop_property_edges"])
@pytest.mark.asyncio
async def test_an_edge_unlink_that_fails_changes_nothing_and_the_retry_leaves_nothing(world, graph, kept_entities):
    await _chat(world, SID)
    if kept_entities:
        await _extract(OTHER, "A", "B")
    await _extract(SID, "A", "B", relations=[("A", "B")])
    before = (base._adjacency(graph), _edges(graph))
    _fail(graph, "zrem", "pg:adj:in:")

    with pytest.raises(HTTPException):
        await _response(SID)

    assert (base._adjacency(graph), _edges(graph)) == before, "all of the unlink or none of it"
    graph.redis_client.failing = None
    await _response(SID)

    assert base._adjacency(graph) == [] and _edges(graph) == {}


@pytest.mark.asyncio
async def test_a_second_pass_that_fails_is_said_and_the_first_pass_count_stays(world, graph, monkeypatch):
    await _chat(world, SID)
    await _extract(OTHER, "Shared")
    await _extract(SID, "Shared")
    real, calls = graph.forget_chat, []

    async def fails_the_second_time(*args):
        calls.append(args)
        if len(calls) > 1:
            raise ConnectionError("graph store down")
        return await real(*args)

    monkeypatch.setattr(graph, "forget_chat", fails_the_second_time)

    body = await _response(SID)

    assert body["data"]["memory_cleanup"]["graph_facts_kept"] == 1
    assert "may remain" in body["message"] and "kept: 1" in body["message"]


@pytest.mark.asyncio
async def test_a_repeated_delete_still_counts_what_the_failed_attempt_released(world, graph):
    await _chat(world, SID)
    await _extract(OTHER, "Shared")
    await _extract(SID, "Shared")
    _fail(graph, "scan_iter", "memory:relations:out:")  # after the entity gave up its reference

    with pytest.raises(HTTPException):
        await _response(SID)

    assert graph.redis_client.ttls[kept_key(SID)] == KEPT_FACTS_TTL
    graph.redis_client.failing = None
    body = await _response(SID)

    assert body["data"]["memory_cleanup"]["graph_facts_kept"] == 1
    assert "were kept (1)" in body["message"]
    assert kept_key(SID) not in graph.redis_client.sets, "dropped once the chat is gone and answered"


@pytest.mark.asyncio
async def test_a_claim_left_behind_is_finished_by_the_next_delete(world, graph):
    await _extract(SID, "Stranded")
    entity = _entities(graph)[ALICE, "Stranded"]
    assert await graph._release(entity, SID) == "remove"  # claimed, and then nothing

    removed, _kept = await graph.forget_chat(OTHER, [ALICE])

    assert _entities(graph) == {} and removed == 0


@pytest.mark.asyncio
async def test_a_stranded_claim_that_cannot_be_finished_does_not_fail_another_delete(world, graph):
    await _extract(SID, "Stranded")
    entity = _entities(graph)[ALICE, "Stranded"]
    await graph._release(entity, SID)
    _fail(graph, "delete", f"memory:entity:{entity['id']}")

    await graph.forget_chat(OTHER, [ALICE])

    assert set(_entities(graph)) == {(ALICE, "Stranded")}


@pytest.mark.asyncio
async def test_no_name_leads_to_a_claimed_entity(world, graph):
    await _extract(SID, "Claimed", "Other")
    claimed = _entities(graph)[ALICE, "Claimed"]
    await graph._release(claimed, SID)
    index = entity_upsert.name_index_key("Claimed")
    graph.redis_client.strings[index] = claimed["id"]  # as a racing adoption would leave it

    assert await entity_upsert.indexed_entity(graph, "Claimed") is None
    assert await graph.get_entity(entity_name="Claimed", owner=UNSCOPED_ALL_USERS) is None
    with pytest.raises(Exception):
        await graph.create_relation("Claimed", "Other", "related_to", chat_id=OTHER)
    await _extract(OTHER, "Claimed")

    assert graph.redis_client.strings[index] != claimed["id"]


@pytest.mark.asyncio
async def test_a_late_activity_whose_removal_fails_stays_claimed_and_is_finished_later(world, graph, monkeypatch):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))
    entity = await _made(graph, "Activity", kind="CONVERSATION", metadata={"session_id": SID})
    monkeypatch.setattr(graph, "create_activity_entity", AsyncMock(return_value=entity))
    log = MagicMock()
    monkeypatch.setattr(activity_store, "logger", log)
    _fail(graph, "delete", f"memory:entity:{entity['id']}")
    activity = ActivityCreate(activity_id="a", type="terminal", user_id="x", content="ls", timestamp="t")

    with pytest.raises(ConnectionError):
        await activity_store._store_single_activity(graph, SID, activity, ALICE)

    assert log.error.call_args.args[1] == entity["id"]
    graph.redis_client.failing = None
    await graph.forget_chat(OTHER, [ALICE])

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_an_empty_object_of_writers_is_not_a_list(world, graph):
    entity = await _made(graph, "Odd", kind="CONVERSATION", metadata={"session_id": SID, "writer_chats": {}})

    assert await graph._release(entity, SID) == "kept"


@pytest.mark.asyncio
async def test_the_delete_claim_is_not_taken_from_a_caller(world, graph):
    entity = await _made(graph, "By hand", metadata={"deleting": SID})

    await graph.forget_chat(OTHER, [ALICE])

    assert "deleting" not in entity["metadata"]
    assert set(_entities(graph)) == {(ALICE, "By hand")}


@pytest.mark.parametrize("kind", ["user", "secret", "secret_usage"])
@pytest.mark.parametrize("claimed_by", [SID, OTHER])
@pytest.mark.asyncio
async def test_the_sweep_never_removes_a_never_removed_type(world, graph, kind, claimed_by):
    entity = await _made(graph, "Record")
    stored = graph.redis_client.docs[f"memory:entity:{entity['id']}"]
    stored["type"], stored["metadata"]["deleting"] = kind, claimed_by

    removed, _kept = await graph.forget_chat(SID, [ALICE])

    assert removed == 0 and set(_entities(graph)) == {(ALICE, "Record")}


@pytest.mark.asyncio
async def test_a_chat_still_stored_is_not_also_reported_as_deleted(world, graph, monkeypatch):
    await _chat(world, SID)
    await _extract(OTHER, "Shared")
    await _extract(SID, "Shared")
    monkeypatch.setattr(world.manager, "_delete_session_files", AsyncMock(side_effect=OSError("read-only")))

    result = await data_storage.delete_conversation(SID, MagicMock(), None)

    assert result["memory_cleanup"]["graph_facts_kept"] == 1
    assert CHAT_KEPT in result["errors"]
    assert not [error for error in result["errors"] if "was deleted" in error]


@pytest.mark.asyncio
async def test_the_data_storage_route_says_kept_entries_in_a_notice_not_as_an_error(world, graph):
    await _chat(world, SID)
    await _extract(OTHER, "Shared")
    await _extract(SID, "Shared")

    result = await data_storage.delete_conversation(SID, MagicMock(), None)

    assert (result["success"], result["errors"]) == (True, [])
    assert "were kept (1)" in result["notice"]


@pytest.mark.asyncio
async def test_the_data_storage_route_keeps_a_graph_failure_in_the_errors(world, graph, monkeypatch):
    await _chat(world, SID)
    real, calls = graph.forget_chat, []

    async def fails_the_second_time(*args):
        calls.append(args)
        if len(calls) > 1:
            raise ConnectionError("graph store down")
        return await real(*args)

    monkeypatch.setattr(graph, "forget_chat", fails_the_second_time)

    result = await data_storage.delete_conversation(SID, MagicMock(), None)

    assert result["success"] is False and result["notice"] is None
    assert [error for error in result["errors"] if "may remain" in error]
