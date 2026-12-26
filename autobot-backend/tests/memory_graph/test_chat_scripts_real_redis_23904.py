# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The writer-provenance Lua scripts against a real Redis with RedisJSON (#23904).

The in-memory graph fake does not run Lua: it mirrors each script in Python. These run the scripts
themselves, on the server the #18417 script tests use (same endpoint, same skip).
"""

import pytest

from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.chat_provenance import chat_metadata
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
