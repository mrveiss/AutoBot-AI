# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The writer-provenance Lua scripts against a real Redis with RedisJSON (#23904).

The in-memory graph fake does not run Lua: it mirrors each script in Python. These run the scripts
themselves, on the server the #18417 script tests use (same endpoint, same skip).
"""

import pytest

from autobot_memory_graph import AutoBotMemoryGraph, entity_upsert
from autobot_memory_graph.chat_provenance import KEPT_FACTS_TTL, chat_metadata, kept_key
from autobot_memory_graph.owner_scope import OwnerScope
from tests.memory_graph import test_get_or_create_entity_real_redis_18417 as real_redis

server = real_redis.server  # the fixture
pytestmark = real_redis.pytestmark
OWNER = OwnerScope.for_user("user-a")


def _graph(client) -> AutoBotMemoryGraph:
    graph = AutoBotMemoryGraph()
    graph._initialized, graph.redis_client, graph.knowledge_base = True, client, None
    return graph


async def _made(graph, name: str, metadata: dict) -> dict:
    entity, _created = await graph.get_or_create_entity("TASK", name, ["o"], metadata, owner=OWNER)
    return entity


async def _meta(client, entity: dict) -> dict:
    return (await client.json().get(f"memory:entity:{entity['id']}"))["metadata"]


@pytest.mark.asyncio
async def test_writers_are_added_and_removed_in_place(server):
    client = real_redis._client(server)
    graph = _graph(client)
    entity = await _made(graph, "Shared", chat_metadata("chat-a"))

    assert await graph.record_chat_writer(entity, "chat-b")
    assert (await _meta(client, entity))["writer_chats"] == ["chat-a", "chat-b"]
    assert await graph._release(entity, "chat-a") == "kept"
    meta = await _meta(client, entity)
    assert meta["writer_chats"] == ["chat-b"] and meta["session_id"] == "chat-b"

    assert await graph._release(entity, "chat-b") == "remove"
    assert await graph._release(entity, "chat-b") == "remove", "a retry is told the same"
    assert not await graph.record_chat_writer(entity, "chat-c"), "a claimed entity takes no writer"
    await client.aclose()


@pytest.mark.asyncio
async def test_a_writer_that_is_not_a_chat_or_not_listed_marks_the_entity_shared(server):
    client = real_redis._client(server)
    graph = _graph(client)
    hand = await _made(graph, "Hand", chat_metadata("chat-a"))
    older = await _made(graph, "Older", {"session_id": "chat-a"})

    await graph.record_chat_writer(hand)
    await graph.record_chat_writer(older, "chat-b")

    for entity in (hand, older):
        assert (await _meta(client, entity))["shared_writers"] is True
        assert await graph._release(entity, "chat-a") == "kept"
    assert (await _meta(client, older))["session_id"] is None
    await client.aclose()


@pytest.mark.asyncio
async def test_matching_relations_are_removed_and_the_list_stays_a_list(server):
    client = real_redis._client(server)
    graph = _graph(client)
    key = "memory:relations:out:x"
    relations = [
        {"to": "a", "created_at": 1, "metadata": {"session_id": "chat-a"}},
        {"to": "b", "created_at": 2, "metadata": {}},
        {"to": "c", "created_at": 3, "metadata": {"session_id": "chat-a"}},
    ]
    await client.json().set(key, "$", {"entity_id": "x", "relations": relations})

    await graph._drop_relations(key, {"chat": "chat-a"})
    assert await client.json().get(key) == {"entity_id": "x", "relations": [relations[1]]}

    await graph._drop_relations(key, {"to": "b", "created_at": 2})
    assert await client.json().get(key) == {"entity_id": "x", "relations": []}
    await client.aclose()


@pytest.mark.asyncio
async def test_forgetting_a_chat_removes_its_entity_and_name_claim(server):
    client = real_redis._client(server)
    graph = _graph(client)
    mine = await _made(graph, "Mine", chat_metadata("chat-a"))

    removed, kept = await graph.forget_chat("chat-a", ["user-a"])

    assert (removed, kept) == (1, set())
    assert not await client.exists(f"memory:entity:{mine['id']}")
    assert [key async for key in client.scan_iter(match="memory:entity_name:*")] == []
    await client.aclose()


@pytest.mark.asyncio
async def test_what_is_kept_is_remembered_with_an_expiry(server):
    client = real_redis._client(server)
    graph = _graph(client)
    entity = await _made(graph, "Shared", chat_metadata("chat-a"))
    await graph.record_chat_writer(entity, "chat-b")

    assert await graph.forget_chat("chat-a", ["user-a"]) == (0, {entity["id"]})
    assert await graph.forget_chat("chat-a", ["user-a"]) == (0, {entity["id"]}), "a repeat counts it too"
    assert 0 < await client.ttl(kept_key("chat-a")) <= KEPT_FACTS_TTL

    await graph.discard_kept("chat-a")
    assert not await client.exists(kept_key("chat-a"))
    await client.aclose()


@pytest.mark.asyncio
async def test_writers_that_are_an_object_are_not_a_list(server):
    client = real_redis._client(server)
    graph = _graph(client)
    entity = await _made(graph, "Odd", {"session_id": "chat-a", "writer_chats": {}})

    await graph.record_chat_writer(entity, "chat-b")

    assert (await _meta(client, entity))["shared_writers"] is True
    assert await graph._release(entity, "chat-a") == "kept"
    await client.aclose()


@pytest.mark.asyncio
async def test_a_claimed_entity_no_longer_owns_its_name(server):
    client = real_redis._client(server)
    graph = _graph(client)
    old = await _made(graph, "Mine", chat_metadata("chat-a"))
    assert await graph._release(old, "chat-a") == "remove"
    await client.set(entity_upsert.name_index_key("Mine"), old["id"])  # as a racing adoption would leave it

    new = await _made(graph, "Mine", chat_metadata("chat-b"))

    assert new["id"] != old["id"]
    assert await client.get(entity_upsert.name_index_key("Mine")) == new["id"]
    await client.aclose()


@pytest.mark.asyncio
async def test_an_edge_is_unlinked_from_both_ends_in_one_transaction(server):
    client = real_redis._client(server)
    graph = _graph(client)
    await graph.graph.add_edge("a", "b", "RELATED_TO", {"session_id": "chat-a"})
    (member,) = await client.smembers("pg:adj:out:a")
    relation, edge_id = member.split("\x00", 1)

    await graph.graph._unlink_edge(edge_id, relation, "a")

    assert [key async for key in client.scan_iter(match="pg:adj:*")] == []
    assert not await client.exists(f"pg:edge:{edge_id}")
    await client.aclose()
