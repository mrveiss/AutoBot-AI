# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MCP search route ANDs a caller filter with the quarantine filter, and never returns a quarantined fact (#18946).

The end-to-end test drives the REAL route -> ``SearchMixin.search`` -> ``VectorSearchEngine`` CPU leg ->
``_query_chromadb`` -> a real in-memory collection. Mocked: the query embedding model, the ownership manager
(Redis-backed) and the singleton lookups that would otherwise reach live services.

``SearchMixin.search`` enforces the quarantine store-side as well, so the route's own ``with_quarantine`` is
defense in depth. The test pins the end-to-end outcome (only the normal fact is returned) and the exact ``where``
reaching the collection, which is one quarantine filter ANDed with the caller's because ``and_where`` is idempotent.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec, patch

import pytest

import knowledge.vector_search_engine as vse
from api.knowledge_mcp import KnowledgeSearchRequest, mcp_search_knowledge_base
from knowledge.quarantine import with_quarantine
from knowledge.search import SearchMixin
from knowledge_base import KnowledgeBase
from testkit.quarantined_kb_collection import SAME_VECTOR, seeded_quarantine_collection


@pytest.mark.asyncio
async def test_mcp_route_ands_caller_filter_with_quarantine():
    mock_kb = create_autospec(KnowledgeBase, instance=True)
    mock_kb.search.return_value = []
    with patch("api.knowledge_mcp.get_knowledge_base_async", return_value=mock_kb):
        await mcp_search_knowledge_base(
            request=KnowledgeSearchRequest(query="q", top_k=5, filters={"category": "docs"}),
            current_user={"user_id": "u"},
        )
    assert mock_kb.search.call_args.kwargs["filters"] == with_quarantine({"category": "docs"})


class _InMemoryKB(SearchMixin):
    """The real search chain over a real in-memory collection; only the embedding and ownership are stubbed."""

    vector_index = None

    def redis_ready(self) -> bool:
        return False  # no Redis client on this host

    def __init__(self, collection) -> None:
        super().__init__()
        self.vector_store = SimpleNamespace(_collection=collection)
        self.chromadb_collection = collection.name
        self.embedding_model_name = "test-model"
        self._space_checked_at = time.monotonic()  # no Redis lookup for a cut-over embedding space
        self.ownership_manager = SimpleNamespace(check_access=AsyncMock(return_value=True))
        self.record_fact_access = AsyncMock()
        self._get_query_embedding = AsyncMock(return_value=SAME_VECTOR)

    def ensure_initialized(self) -> None:
        """No-op: the collection is already bound."""


@pytest.mark.asyncio
async def test_mcp_route_with_caller_filter_never_returns_a_quarantined_fact():
    collection = seeded_quarantine_collection("mcp_route_quarantine_18946_test")
    kb = _InMemoryKB(collection)
    caller_filters = {"category": "docs"}
    assert len(collection.get(where=caller_filters)["ids"]) == 2  # both facts match the caller's filter alone
    engine_patch = "knowledge.search_components.basic_vector_search.get_vector_search_engine"
    with (
        patch("api.knowledge_mcp.get_knowledge_base_async", return_value=kb),
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)),
        patch(engine_patch, AsyncMock(return_value=vse.VectorSearchEngine())),
        patch.object(vse, "_npu_enabled", return_value=False),
        patch.object(vse, "_gpu_available", return_value=False),
        patch.object(collection, "query", wraps=collection.query) as query_spy,
    ):
        response = await mcp_search_knowledge_base(
            request=KnowledgeSearchRequest(query="docs fact", top_k=5, filters=caller_filters),
            current_user={"user_id": "u"},
        )
    assert response["success"] is True
    assert [r["content"] for r in response["results"]] == ["a normal docs fact"]  # the normal fact is present
    assert query_spy.call_args.kwargs["where"] == with_quarantine(caller_filters)  # the where reached the store
