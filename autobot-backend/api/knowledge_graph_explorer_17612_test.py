# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The graph view's reads fail when a store cannot be read, and a pipeline run is announced (#17612)."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from api import knowledge_graph_routes as routes
from api.schemas_knowledge import PipelineRunRequest
from knowledge.summary_search import SummarySearchService

USER = {"user_id": "alice", "role": "user"}


def _unreadable_client(existing):
    """A summary store whose collection lookup fails; *existing* is what the absence check finds."""
    client = MagicMock()
    client.get_collection = AsyncMock(side_effect=ValueError("no such collection"))
    client.get_collection_or_none = AsyncMock(return_value=existing)
    return client


@pytest.mark.asyncio
async def test_relationship_read_failure_is_not_an_empty_list():
    redis = MagicMock()
    redis.smembers = AsyncMock(side_effect=ConnectionError("down"))
    with pytest.raises(ConnectionError):
        await routes._get_relationships_from_redis(redis, "e1", None, 10)


@pytest.mark.asyncio
async def test_never_stored_summaries_read_as_empty():
    service = SummarySearchService(_unreadable_client(existing=None))
    assert await service.drill_down(uuid4()) == {"summary": None, "children": []}
    assert (await service.get_document_overview(uuid4()))["section_summaries"] == []


@pytest.mark.asyncio
async def test_unreadable_summaries_raise():
    service = SummarySearchService(_unreadable_client(existing=MagicMock()))
    with pytest.raises(ValueError):
        await service.drill_down(uuid4())
    with pytest.raises(ValueError):
        await service.get_document_overview(uuid4())


@pytest.mark.asyncio
async def test_drill_down_keeps_only_children_of_readable_facts():
    mine = {"id": "c1", "content": "mine", "metadata": {"document_id": "mine"}}
    other = {"id": "c2", "content": "other", "metadata": {"document_id": "other"}}
    parent = {"id": "p", "content": "parent", "metadata": {"document_id": "mine"}}
    service = MagicMock()
    service.drill_down = AsyncMock(return_value={"summary": parent, "children": [mine, other]})

    async def readable(summaries, _kb, _reader):
        return [s for s in summaries if s["metadata"]["document_id"] == "mine"]

    with (
        patch("knowledge.summary_search.SummarySearchService", return_value=service),
        patch("knowledge.backends.get_async_default_client", AsyncMock()),
        patch("knowledge.get_knowledge_base", AsyncMock()),
        patch.object(routes, "visible_summaries", readable),
    ):
        result = await routes.drill_down_summary(str(uuid4()), USER)
    assert result["children"] == [mine]


@pytest.mark.asyncio
async def test_pipeline_run_notes_a_knowledge_change():
    doc_id = str(uuid4())
    kb = MagicMock()
    kb.get_fact = MagicMock(return_value={"content": "text", "metadata": {"owner_id": "alice"}})
    kb.ownership_manager.check_access = AsyncMock(return_value=True)
    result = MagicMock(
        entities_count=1,
        relationships_count=0,
        events_count=0,
        summaries_count=0,
        chunks_count=1,
        stages_completed=["extract"],
        errors=[],
    )
    runner = MagicMock(run=AsyncMock(return_value=result))
    with (
        patch.object(routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(routes, "note_unlisted_change") as noted,
        patch("knowledge.pipeline.runner.PipelineRunner", return_value=runner),
    ):
        await routes.run_pipeline(PipelineRunRequest(document_id=doc_id), MagicMock(), USER)
    noted.assert_called_once_with()
