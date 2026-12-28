# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed search leg keeps what was found, marked degraded; it raises only when nothing was (#22373)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from advanced_rag_optimizer import AdvancedRAGOptimizer, RAGMetrics, RankedResult
from autobot_shared.embedding_model import SearchFailedError, TransientEmbeddingError
from autobot_shared.error_boundaries.decorators import error_boundary
from autobot_shared.partial_search import DEGRADED_KEY, PartialSearch, settle_search, was_degraded
from initialization.search_handlers import register_search_handlers
from knowledge.search import SearchMixin
from knowledge.search_components.hybrid_search import HybridSearcher
from knowledge.search_components.keyword_search import KeywordSearcher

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
async def test_an_unexpected_semantic_error_keeps_the_keyword_hits_and_marks_them():
    optimizer = _optimizer([{"content": "redis restarts nightly", "metadata": {}}])
    optimizer.kb.search = AsyncMock(side_effect=TypeError("unexpected"))

    results, metrics = await optimizer.advanced_search("redis", max_results=5)

    assert [r.content for r in results] == ["redis restarts nightly"] and metrics.degraded


@pytest.mark.asyncio
async def test_with_embeddings_down_and_no_keyword_hit_the_search_fails():
    with pytest.raises(SearchFailedError):
        await _optimizer([]).advanced_search("redis worker", max_results=5)


def test_settle_raises_only_when_a_leg_failed_and_nothing_else_was_found():
    failure = TransientEmbeddingError("down")
    assert settle_search([], None) == []
    with pytest.raises(TransientEmbeddingError):
        settle_search([], failure)
    assert was_degraded(settle_search([{"content": "x"}], failure))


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


_GONE = {
    "rejected": {"verification_status": "rejected"},
    "expired": {"valid_until": "2000-01-01T00:00:00+00:00"},
    "not-yet-valid": {"valid_from": "2999-01-01T00:00:00+00:00"},
}


@pytest.mark.asyncio
async def test_with_embeddings_down_only_facts_that_may_be_served_are_returned():
    facts = [{"content": f"redis worker {name}", "metadata": {"fact_id": name, **meta}} for name, meta in _GONE.items()]

    results, _ = await _optimizer([*facts, _FACT]).advanced_search("redis worker", max_results=10)

    assert [r.content for r in results] == [_FACT["content"]]


@pytest.mark.asyncio
async def test_with_embeddings_down_a_stop_word_alone_is_not_a_match():
    optimizer = _optimizer([{"content": "a list is kept in this table", "metadata": {}}])
    optimizer._bm25_hybrid_enabled = False  # the substring scorer, which matches "a" and "is" anywhere

    with pytest.raises(SearchFailedError):
        await optimizer.advanced_search("what is a port", max_results=5)


@pytest.mark.asyncio
async def test_a_failed_keyword_leg_marks_the_semantic_results_degraded():
    optimizer = _optimizer([])
    optimizer.kb.search = AsyncMock(return_value=[{**_FACT, "score": 0.9}])
    optimizer.kb.get_all_facts = AsyncMock(side_effect=ConnectionError("redis down"))

    results, metrics = await optimizer.advanced_search("redis worker", max_results=5)

    assert [r.content for r in results] == [_FACT["content"]]
    assert metrics.degraded is True and results[0].metadata[DEGRADED_KEY] is True


class _TwoRounds:
    """A refiner that searches twice and answers with the second round, as the real one does."""

    async def adaptive_refine(self, query, search_fn):
        await search_fn(query)
        return await search_fn("refined"), [{"query": "refined"}]


async def _keep_all(found):
    return found


@pytest.mark.asyncio
async def test_the_refiner_and_its_log_see_only_what_the_caller_may_read(monkeypatch):
    prompts, log = [], MagicMock()

    async def _answer(_refiner, prompt):
        prompts.append(prompt)
        return "RELEVANT: no\nSCORE: 0.1\nREFINED_QUERY: reworded question\nREASON: too little"

    async def _keep_own(found):
        return [r for r in found if r.metadata["owner"] == "me"]

    monkeypatch.setattr("rlm.rag_refiner.AdaptiveRAGRefiner._call_llm", _answer)
    monkeypatch.setattr("rlm.rag_refiner.logger", log)
    scores = {"semantic_score": 0.9, "keyword_score": 0.0, "hybrid_score": 0.6}
    found = [
        RankedResult(content=text, metadata={"owner": owner}, relevance_rank=1, source_path="", **scores)
        for owner, text in (("me", "my entry"), ("other", "hidden entry"))
    ]
    optimizer = AdvancedRAGOptimizer()
    optimizer.advanced_search = AsyncMock(return_value=(found, RAGMetrics()))

    await optimizer.advanced_search_with_refinement("first question", keep=_keep_own)

    assert prompts and all("my entry" in p and "hidden entry" not in p for p in prompts)
    logged = str(log.mock_calls)
    assert "RAG refine round" in logged
    assert not any(text in logged for text in ("hidden entry", "first question", "reworded question"))


@pytest.mark.asyncio
async def test_a_failed_refinement_round_keeps_the_earlier_results(monkeypatch):
    monkeypatch.setattr("rlm.rag_refiner.AdaptiveRAGRefiner", _TwoRounds)
    scores = {"semantic_score": 0.9, "keyword_score": 0.0, "hybrid_score": 0.6}
    first = RankedResult(content="found first", metadata={}, relevance_rank=1, source_path="", **scores)
    failure = SearchFailedError("down")
    optimizer = AdvancedRAGOptimizer()
    optimizer.advanced_search = AsyncMock(side_effect=[([first], RAGMetrics()), failure, failure])

    results, metrics, _ = await optimizer.advanced_search_with_refinement("q", keep=_keep_all)

    assert [r.content for r in results] == ["found first"] and metrics.degraded is True
    assert results[0].metadata[DEGRADED_KEY] is True and first.metadata == {}


@pytest.mark.asyncio
async def test_keyword_search_without_a_redis_client_fails_instead_of_finding_nothing():
    with pytest.raises(SearchFailedError):
        await KeywordSearcher(None).search("redis", 5)


class _KB(SearchMixin):
    """The real search entry point; only the two pipelines under it fail."""

    def ensure_initialized(self) -> None:
        """No-op: irrelevant to this path."""

    def redis_ready(self) -> bool:
        return False

    async def _execute_search_pipeline(self, *_args, **_kwargs):
        raise TransientEmbeddingError("down")

    async def _execute_multi_query_search(self, *_args, **_kwargs):
        raise TransientEmbeddingError("down")


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{"limit": 5}, {"require_terms": ["redis"]}], ids=["enhanced", "advanced"])
async def test_the_dict_search_paths_let_a_failed_search_through(params):
    with pytest.raises(SearchFailedError):
        await _KB().search("redis worker", **params)
