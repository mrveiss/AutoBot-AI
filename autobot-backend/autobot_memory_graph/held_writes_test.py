# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""These entries stay off until each is found by its exact id and is removed together with its chat, user or secret."""

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from agents.graph_entity_extractor import GraphEntityExtractor
from api.chat_activity_store import _process_activity_batch
from api.entity_extraction import extract_entities, extract_entities_batch
from api.schemas_chat import ActivityCreate
from api.schemas_knowledge import BatchExtractionRequest, EntityExtractionRequest
from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.held_writes import HELD_CONDITION
from autobot_memory_graph.owner_scope import OwnerScope
from chat_history.graph_owner import create_entity_on_missing
from chat_history.session import SessionMixin
from tasks.memory_tasks import _async_update_graph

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


_EXTRACTION = EntityExtractionRequest(conversation_id=_SESSION, messages=[{"role": "user", "content": "x"}])
_PRINCIPAL = {"user_id": "user-1"}


def _extractor() -> GraphEntityExtractor:
    """A real extractor whose model agent and graph are watched."""
    return GraphEntityExtractor(Mock(), Mock())


def _assert_held(extractor: GraphEntityExtractor, answer: dict) -> None:
    assert extractor.extractor.mock_calls == [] and extractor.graph.mock_calls == []
    assert (answer["success"], answer["entities_created"], answer["relations_created"]) == (False, 0, 0)
    assert [HELD_CONDITION in error for error in answer["errors"]] == [True]


@pytest.mark.asyncio
async def test_held_extraction_runs_no_model_stores_nothing_and_says_why() -> None:
    extractor = _extractor()

    response = await extract_entities(extraction_request=_EXTRACTION, extractor=extractor, current_user=_PRINCIPAL)

    _assert_held(extractor, json.loads(response.body))


@pytest.mark.asyncio
async def test_held_batch_extraction_counts_no_success() -> None:
    extractor = _extractor()
    batch = BatchExtractionRequest(conversations=[_EXTRACTION])

    response = await extract_entities_batch(batch_request=batch, extractor=extractor, current_user=_PRINCIPAL)

    body = json.loads(response.body)
    assert (body["success"], body["successful_extractions"], body["failed_extractions"]) == (False, 0, 1)
    _assert_held(extractor, body["results"][0])


@pytest.mark.asyncio
async def test_held_memory_task_opens_no_graph_and_reports_it() -> None:
    entity = {"name": "n"}  # no type: its default is a valid one, so only the hold keeps it out

    with patch("autobot_memory_graph.AutoBotMemoryGraph") as graph_class:
        result = await _async_update_graph(_SESSION, [entity], [], "user-1")

    graph_class.assert_not_called()
    assert (result["status"], result["reason"], result["entities_written"]) == ("held", HELD_CONDITION, 0)
