# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""These entries stay off until each is found by its exact id and is removed together with its chat, user or secret."""

from unittest.mock import AsyncMock

import pytest

from api.chat_activity_store import _process_activity_batch
from api.schemas_chat import ActivityCreate
from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.owner_scope import OwnerScope
from chat_history.graph_owner import create_entity_on_missing
from chat_history.session import SessionMixin

_SESSION = "00000000-0000-4000-8000-000000000001"

_GRAPH_WRITES = {
    "create_conversation_entity": {"session_id": _SESSION, "owner": OwnerScope.system()},
    "create_user_entity": {"user_id": "user-1", "username": "user"},
    "create_chat_session_entity": {"session_id": _SESSION, "owner_id": "user-1"},
    "create_activity_entity": {"activity_type": "chat", "session_id": _SESSION, "user_id": "user-1", "content": "x"},
    "create_secret_entity": {
        "name": "entry",
        "secret_type": "api_key",  # pragma: allowlist secret
        "owner_id": "user-1",
    },
}


def _graph() -> AutoBotMemoryGraph:
    """A real graph whose storage calls are watched."""
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = AsyncMock()
    graph.create_entity = AsyncMock()
    graph.search_entities = AsyncMock(return_value=[])
    graph.add_observations = AsyncMock()
    return graph


def _assert_nothing_stored(graph: AutoBotMemoryGraph) -> None:
    graph.create_entity.assert_not_awaited()
    graph.add_observations.assert_not_awaited()
    assert graph.redis_client.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("writer", sorted(_GRAPH_WRITES))
async def test_held_graph_write_stores_nothing_and_the_caller_succeeds(writer) -> None:
    graph = _graph()

    assert await getattr(graph, writer)(**_GRAPH_WRITES[writer]) is None

    _assert_nothing_stored(graph)


@pytest.mark.asyncio
async def test_held_conversation_append_stores_nothing() -> None:
    graph = _graph()
    session = SessionMixin.__new__(SessionMixin)
    session.memory_graph = graph

    await session._update_memory_graph_entity(_SESSION, [], "name", "2027-01-01T00:00:00")
    await create_entity_on_missing(graph, _SESSION, "name", {"topics": [], "entity_mentions": []}, [], None)

    _assert_nothing_stored(graph)


@pytest.mark.asyncio
async def test_held_activity_is_counted_as_not_stored() -> None:
    graph = _graph()
    activity = ActivityCreate(activity_id="a-1", type="terminal", user_id="user-1", content="x", timestamp="t")

    result = await _process_activity_batch(graph, _SESSION, [activity], "request-1", "user-1")

    assert result == {"stored_count": 0, "failed_count": 1, "stored_ids": []}
