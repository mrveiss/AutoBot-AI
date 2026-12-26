# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deleting a chat removes its facts from the memory graph (#23904).

Entities are written by the real graph and the real extraction task and removed through the
real delete route; only Redis is in memory. A chat's own conversation entity is written with
``create_entity`` and the canonical type: the lower-case types the chat writers pass today are
refused by the graph (#13805).
"""

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import api.chat_memory_cleanup as cleanup
from api import chat_memory_cleanup_test as memory_world
from api.chat_activity_store import _store_single_activity
from api.schemas_chat import ActivityCreate
from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.owner_scope import OwnerScope
from chat_history import conversation_tombstone
from tasks.memory_tasks import _async_update_graph
from testkit.fake_memory_graph_redis import FakeGraphRedis

ALICE, BOB = "alice-id", "bob-id"
OTHER, SID, _delete = memory_world.OTHER, memory_world.SID, memory_world._delete
world = memory_world.world  # the stored chats and memory stores of the #23894 tests


@pytest.fixture
def graph(monkeypatch) -> AutoBotMemoryGraph:
    built = AutoBotMemoryGraph()
    built.redis_client = FakeGraphRedis()
    built._initialized = True
    monkeypatch.setattr(cleanup, "_graph", built)
    monkeypatch.setattr("autobot_memory_graph.AutoBotMemoryGraph", lambda: built)
    return built


async def _chat(world, session_id: str) -> None:
    await world.manager.save_session(
        session_id, messages=[{"sender": "user", "text": "hi", "timestamp": "t"}], metadata={"user_id": ALICE}
    )


async def _extract(session_id: str, *names: str, relations=()) -> dict:
    """What the queued extraction task writes for one turn."""
    entities = [{"name": name, "type": "TASK", "properties": {"seen": session_id[:4]}} for name in names]
    edges = [{"source": a, "target": b, "relation_type": "related_to"} for a, b in relations]
    return await _async_update_graph(session_id, entities, edges, ALICE)


async def _made(graph, name: str, *, owner: str = ALICE, kind: str = "TASK", metadata=None) -> dict:
    return await graph.create_entity(kind, name, ["o"], metadata, owner=OwnerScope.for_user(owner))


def _entities(graph) -> dict:
    docs = graph.redis_client.docs.items()
    return {(d["owner_user_id"], d["name"]): d for key, d in docs if key.startswith("memory:entity:")}


def _relations(graph) -> set:
    """Every stored relation as (direction, node name or id, other end)."""
    names = {d["id"]: d["name"] for d in _entities(graph).values()}
    found = set()
    for key, doc in graph.redis_client.docs.items():
        if key.startswith("memory:relations:"):
            direction, node = key.split(":")[2:]
            for rel in doc["relations"]:
                other = rel["to" if direction == "out" else "from"]
                found.add((direction, names.get(node, node), names.get(other, other)))
    return found


@pytest.mark.asyncio
async def test_what_one_chat_wrote_goes_and_a_shared_entity_stays_without_it(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine", "Shared")
    await _extract(OTHER, "Shared")

    data = await _delete(SID)

    left = _entities(graph)
    assert set(left) == {(ALICE, "Shared")}
    assert left[ALICE, "Shared"]["metadata"]["writer_chats"] == [OTHER]
    assert left[ALICE, "Shared"]["metadata"]["session_id"] == OTHER
    assert data["memory_cleanup"]["graph_facts_deleted"] == 1
    assert data["memory_cleanup"]["graph_facts_error"] is None


@pytest.mark.asyncio
async def test_the_last_chat_of_a_shared_entity_takes_it(world, graph):
    await _chat(world, SID)
    await _chat(world, OTHER)
    await _extract(SID, "Shared")
    await _extract(OTHER, "Shared")

    await _delete(SID)
    await _delete(OTHER)

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_another_owner_s_entity_with_the_same_name_is_untouched(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Project")
    theirs = await _made(graph, "Project", owner=BOB, metadata={"session_id": SID, "writer_chats": [SID]})

    await _delete(SID)

    assert set(_entities(graph)) == {(BOB, "Project")}
    assert _entities(graph)[BOB, "Project"] == theirs


@pytest.mark.asyncio
async def test_what_a_person_made_or_edited_is_never_removed(world, graph):
    await _chat(world, SID)
    await _made(graph, "By hand")
    await _extract(SID, "Edited")
    await graph.add_observations("Edited", ["a person wrote this"])
    await _made(graph, "Mine before")
    await _extract(SID, "Mine before")

    await _delete(SID)

    assert {name for _owner, name in _entities(graph)} == {"By hand", "Edited", "Mine before"}


@pytest.mark.asyncio
async def test_an_older_entity_stays_unless_it_is_the_chat_s_own_record(world, graph):
    await _chat(world, SID)
    await _made(graph, "Old fact", metadata={"session_id": SID})
    await _made(graph, "Conversation 6a1d0b6f", kind="CONVERSATION", metadata={"session_id": SID})

    await _delete(SID)

    assert set(_entities(graph)) == {(ALICE, "Old fact")}
    assert _entities(graph)[ALICE, "Old fact"]["metadata"]["session_id"] is None


@pytest.mark.asyncio
async def test_no_relation_index_or_graph_node_is_left_behind(world, graph):
    await _chat(world, SID)
    await _extract(OTHER, "Kept", "Also kept")
    await _extract(SID, "Kept", "Also kept", "Mine", relations=[("Kept", "Mine"), ("Kept", "Also kept")])
    await _extract(OTHER, "Kept", "Also kept", relations=[("Also kept", "Kept")])
    mine = _entities(graph)[ALICE, "Mine"]["id"]

    await _delete(SID)

    assert _relations(graph) == {("out", "Also kept", "Kept"), ("in", "Kept", "Also kept")}
    store = graph.redis_client
    assert not [key for key in (*store.docs, *store.hashes) if mine in key]
    assert not [value for value in store.strings.values() if value == mine]
    edges = [edge for key, edge in store.hashes.items() if key.startswith("pg:edge:")]
    assert [edge["session_id"] for edge in edges] == [OTHER]


@pytest.mark.asyncio
async def test_a_graph_that_fails_keeps_the_chat_and_the_retry_finishes(world, graph):
    await _chat(world, SID)
    await _extract(SID, "Mine")
    graph.redis_client.failing = "delete"

    with pytest.raises(HTTPException) as refused:
        await _delete(SID)

    assert refused.value.status_code == 503 and "memory graph facts" in refused.value.detail
    assert "graph store down" not in refused.value.detail
    assert (world.chats / f"{SID}_chat.json").exists()

    graph.redis_client.failing = None
    await _delete(SID)

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_an_extraction_after_the_delete_writes_nothing(world, graph):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))  # what delete_session writes

    result = await _extract(SID, "Late")

    assert result["status"] == "skipped" and _entities(graph) == {}


@pytest.mark.asyncio
async def test_an_extraction_that_raced_the_delete_takes_its_facts_back(world, graph, monkeypatch):
    monkeypatch.setattr(conversation_tombstone, "chat_was_deleted", AsyncMock(side_effect=[False, True]))

    await _extract(SID, "Late")

    assert _entities(graph) == {}


@pytest.mark.asyncio
async def test_a_late_activity_takes_itself_back(world, graph, monkeypatch):
    world.tombstones.add(conversation_tombstone.tombstone_key(SID))
    entity = await _made(graph, "Activity", metadata={"session_id": SID})
    monkeypatch.setattr(graph, "create_activity_entity", AsyncMock(return_value=entity))
    activity = ActivityCreate(activity_id="a", type="terminal", user_id="x", content="ls", timestamp="t")

    await _store_single_activity(graph, SID, activity, ALICE)

    assert _entities(graph) == {}
