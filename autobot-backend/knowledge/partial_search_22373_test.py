# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed search leg keeps what was found, marked degraded; it raises only when nothing was (#22373)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from advanced_rag_optimizer import AdvancedRAGOptimizer
from autobot_shared.embedding_model import SearchFailedError, TransientEmbeddingError
from autobot_shared.error_boundaries.decorators import error_boundary
from autobot_shared.partial_search import DEGRADED_KEY, PartialSearch, settle, was_degraded
from initialization.search_handlers import register_search_handlers
from knowledge.search_components.hybrid_search import HybridSearcher

_FACT = {"content": "autobot restarts the redis worker", "metadata": {"fact_id": "f1"}}


def _optimizer(facts: list) -> AdvancedRAGOptimizer:
    """The real optimizer with the embeddings down; keyword search reads *facts*."""
    optimizer = AdvancedRAGOptimizer()
    optimizer.kb = AsyncMock()
    optimizer.kb.search = AsyncMock(side_effect=TransientEmbeddingError("embeddings down"))
    optimizer.kb.get_all_facts = AsyncMock(return_value=facts)
    optimizer._rerank_with_cross_encoder = AsyncMock(side_effect=lambda _q, results: results)
    return optimizer


@pytest.mark.asyncio
async def test_with_embeddings_down_a_keyword_hit_is_still_returned_and_marked_degraded():
    results, metrics = await _optimizer([_FACT]).advanced_search("redis worker", max_results=5)

    assert [r.content for r in results] == [_FACT["content"]]
    assert metrics.degraded is True
    assert results[0].metadata[DEGRADED_KEY] is True
    assert DEGRADED_KEY not in _FACT["metadata"], "the stored fact must not be flagged"


@pytest.mark.asyncio
async def test_with_embeddings_down_and_no_keyword_hit_the_search_fails():
    with pytest.raises(SearchFailedError):
        await _optimizer([]).advanced_search("redis worker", max_results=5)


def test_settle_raises_only_when_a_leg_failed_and_nothing_else_was_found():
    failure = TransientEmbeddingError("down")
    assert settle([], None) == []
    with pytest.raises(TransientEmbeddingError):
        settle([], failure)
    assert was_degraded(settle([{"content": "x"}], failure))


@pytest.mark.asyncio
async def test_a_failed_leg_is_remembered_and_the_others_carry_on():
    partial = PartialSearch()

    assert await partial.leg(AsyncMock(side_effect=SearchFailedError("x"))()) == []
    assert await partial.leg(AsyncMock(return_value=[{"content": "y"}])()) == [{"content": "y"}]
    assert partial.degraded


@pytest.mark.asyncio
async def test_a_failed_view_with_an_empty_fusion_is_a_failed_search():
    searcher = HybridSearcher(
        semantic_search_func=AsyncMock(return_value=[]),
        keyword_search_func=AsyncMock(side_effect=SearchFailedError("redis down")),
    )

    with pytest.raises(SearchFailedError):
        await searcher.search_with_provenance("q", 5)


@pytest.mark.asyncio
async def test_the_error_boundary_passes_a_failed_search_through_without_retrying():
    calls = []

    @error_boundary(component="test", function="search", max_retries=3)
    async def _search():
        calls.append(1)
        raise SearchFailedError("down")

    with pytest.raises(SearchFailedError):
        await _search()
    assert len(calls) == 1


def test_a_failed_search_is_answered_with_503_on_any_route():
    app = FastAPI()
    register_search_handlers(app)

    @app.get("/search")
    async def _route():
        raise TransientEmbeddingError("internal detail")

    response = TestClient(app, raise_server_exceptions=False).get("/search")

    assert response.status_code == 503
    assert response.json() == {"detail": "Knowledge search failed"}
