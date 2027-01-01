# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Regression tests for the knowledge base behind api/knowledge_mcp.py (#13026, #18122).

The routes read the one shared instance from ``knowledge_factory``; they used to
build a second one that nothing initialised. The handler tests call the route
coroutines directly and patch the accessor with a
``create_autospec(KnowledgeBase, instance=True)``, so an incompatible call raises
the real production ``TypeError``.
"""

from __future__ import annotations

from unittest.mock import create_autospec, patch

import pytest
from fastapi import HTTPException

from api import knowledge_mcp
from api.knowledge_mcp import (
    KnowledgeSearchRequest,
    KnowledgeStatsRequest,
    mcp_search_knowledge_base,
    mcp_summarize_knowledge_topic,
)
from knowledge.ownership import KnowledgeOwnership
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER
from knowledge_base import KnowledgeBase


@pytest.mark.asyncio
async def test_a_route_reads_the_canonical_instance_and_builds_none_of_its_own():
    """#18122: the module has no constructor of its own; the factory's instance is the one used."""
    kb = object()
    with patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=kb) as accessor:
        assert await knowledge_mcp._live_knowledge_base() is kb
    accessor.assert_awaited_once()
    assert not hasattr(knowledge_mcp, "KnowledgeBase")
    assert not hasattr(knowledge_mcp, "get_knowledge_base")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda user: knowledge_mcp.mcp_search_knowledge_base(KnowledgeSearchRequest(query="q"), user),
        lambda user: knowledge_mcp.mcp_get_knowledge_stats(KnowledgeStatsRequest(), user),
        lambda user: knowledge_mcp.list_kb_resources(user),
        lambda user: knowledge_mcp.read_kb_resource({"uri": "kb://stats"}, user),
        lambda user: knowledge_mcp.mcp_redis_vector_operations({"operation": "info"}, user),
    ],
    ids=["search", "stats", "list", "read", "vector_ops"],
)
async def test_a_route_answers_503_when_the_knowledge_base_cannot_be_initialised(call):
    with patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=None):
        with pytest.raises(HTTPException) as refused:
            await call({"user_id": "test-user"})
    assert refused.value.status_code == 503


@pytest.mark.asyncio
async def test_health_reports_unhealthy_without_starting_the_knowledge_base():
    with patch.object(knowledge_mcp, "get_knowledge_base_async") as start:
        with patch.object(knowledge_mcp, "peek_knowledge_base", return_value=None):
            response = await knowledge_mcp.mcp_health()
    start.assert_not_called()
    assert response == {"status": "unhealthy", "error": "Knowledge base not available"}


@pytest.mark.asyncio
async def test_mcp_search_knowledge_base_returns_real_content_and_applies_quarantine():
    mock_kb = create_autospec(KnowledgeBase, instance=True)
    mock_kb.search.return_value = [
        {"content": "AutoBot uses Redis", "score": 0.9, "metadata": {"owner_id": "test-user", "visibility": "private"}}
    ]
    mock_kb.ownership_manager = KnowledgeOwnership(None)  # #16665: results are scoped to the caller

    with patch("api.knowledge_mcp.get_knowledge_base_async", return_value=mock_kb):
        response = await mcp_search_knowledge_base(
            request=KnowledgeSearchRequest(query="redis", top_k=5),
            current_user={"user_id": "test-user"},
        )

    assert response["success"] is True
    assert response["results"][0]["content"] == "AutoBot uses Redis"
    mock_kb.search.assert_called_once_with(query="redis", top_k=10, filters=RESEARCH_QUARANTINE_FILTER)


@pytest.mark.asyncio
async def test_mcp_summarize_knowledge_topic_returns_real_content():
    mock_kb = create_autospec(KnowledgeBase, instance=True)
    mock_kb.search.return_value = [
        {"content": "AutoBot uses Redis for caching.", "metadata": {"owner_id": "test-user", "visibility": "private"}}
    ]
    mock_kb.ownership_manager = KnowledgeOwnership(None)  # #16665: results are scoped to the caller
    del mock_kb.llm  # KnowledgeBase has no `llm` attribute -- exercise the truncation fallback

    with patch("api.knowledge_mcp.get_knowledge_base_async", return_value=mock_kb):
        response = await mcp_summarize_knowledge_topic(
            request={"topic": "redis"},
            current_user={"user_id": "test-user"},
        )

    assert response["success"] is True
    assert "Redis" in response["summary"]
    assert response["source_count"] == 1
    mock_kb.search.assert_called_once_with(query="redis", top_k=10, filters=RESEARCH_QUARANTINE_FILTER)
