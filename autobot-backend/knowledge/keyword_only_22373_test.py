# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What keyword search alone returns when semantic search is down, and how a partial answer is carried (#22373)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from advanced_rag_optimizer import AdvancedRAGOptimizer, RAGMetrics, RankedResult
from autobot_shared.embedding_model import SearchFailedError, TransientEmbeddingError
from autobot_shared.partial_search import PARTIAL_SEARCH_NOTE
from knowledge.facts import FactsMixin
from services.claim_classifier import ClaimClassifier
from services.graph_rag_metrics import GraphRAGMetrics
from services.retrieval_dispatcher import _run_kag


def _ranked(content: str, semantic: float = 0.0) -> RankedResult:
    scores = {"semantic_score": semantic, "keyword_score": 0.1, "hybrid_score": 0.1}
    return RankedResult(content=content, metadata={}, relevance_rank=1, source_path="", **scores)


async def _keyword_only(query: str, *contents: str) -> list:
    """The contents the real optimizer returns for *query* with the embeddings down."""
    optimizer = AdvancedRAGOptimizer()
    optimizer.kb = SimpleNamespace(
        search=AsyncMock(side_effect=TransientEmbeddingError("down")),
        get_all_facts=AsyncMock(return_value=[{"content": text, "metadata": {}} for text in contents]),
    )
    optimizer._rerank_with_cross_encoder = AsyncMock(side_effect=lambda _q, results: results)
    results, _ = await optimizer.advanced_search(query, max_results=10)
    return [result.content for result in results]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query, hit",
    [
        ("c++", "the parser is written in C++."),
        ("servisu", "serviss ir apturēts"),
        ("restartēt", "restartēšana notiek naktī"),
        ("client", "call get_redis_client first"),
        ("restart", "restarting takes a minute"),
    ],
)
async def test_a_query_term_matches_by_its_beginning_anywhere(query, hit):
    assert await _keyword_only(query, hit, "nothing about the matter") == [hit]


@pytest.mark.asyncio
async def test_stop_words_in_a_longer_query_match_nothing():
    noise = "a list is kept in this table"

    assert await _keyword_only("is a redis worker", noise, "the redis queue") == ["the redis queue"]


@pytest.mark.asyncio
async def test_a_short_term_must_be_a_whole_token():
    with pytest.raises(SearchFailedError):
        await _keyword_only("vm", "the nvme disk")


@pytest.mark.asyncio
async def test_a_query_of_stop_words_only_is_not_filtered():
    assert await _keyword_only("what is the", "what is the plan") == ["what is the plan"]


class _DownStore(FactsMixin):
    """The real ``get_all_facts`` over a store that cannot be reached."""

    def __init__(self) -> None:
        """No store to set up."""

    def ensure_initialized(self) -> None:
        """No-op: irrelevant to this path."""

    def redis(self):
        raise ConnectionError("redis down")


@pytest.mark.asyncio
async def test_a_failing_fact_store_marks_the_semantic_results_degraded():
    optimizer = AdvancedRAGOptimizer()
    optimizer.kb = _DownStore()
    optimizer.kb.search = AsyncMock(return_value=[{"content": "hit", "metadata": {}, "score": 0.9}])

    results, metrics = await optimizer.advanced_search("hit", max_results=5)

    assert [r.content for r in results] == ["hit"] and metrics.degraded is True
    assert await _DownStore().get_all_facts() == []  # every other caller reads as before


def test_the_floor_exempts_each_keyword_only_hit_of_a_degraded_search():
    keyword, weak = _ranked("keyword"), _ranked("weak semantic", semantic=0.1)

    assert AdvancedRAGOptimizer._apply_relevance_floor([keyword, weak], 0.5, True) == [keyword]
    assert AdvancedRAGOptimizer._apply_relevance_floor([keyword, weak], 0.5) == []


@pytest.mark.asyncio
async def test_a_degraded_graph_search_carries_the_note_and_the_flag():
    metrics = GraphRAGMetrics()
    metrics.copy_from_rag_metrics(RAGMetrics(degraded=True))
    graph = SimpleNamespace(graph_aware_search=AsyncMock(return_value=([_ranked("hit")], metrics)))

    context, returned = await _run_kag("q", graph, None, object(), object())

    assert context.startswith(PARTIAL_SEARCH_NOTE) and returned.degraded is True


@pytest.mark.asyncio
async def test_the_claim_classifier_reads_the_hits_a_knowledge_base_returns():
    hit = {"content": "the service runs", "score": 0.9, "metadata": {"visibility": "public"}, "node_id": "n1"}
    kb = SimpleNamespace(search=AsyncMock(return_value=[hit]))

    results = await ClaimClassifier(kb)._search_knowledge_base("the service runs")
    _status, _confidence, sources, _conflict = ClaimClassifier(kb)._evaluate_kb_results(results)

    kb.search.assert_awaited_once_with("the service runs", top_k=5)
    assert [(s.source_id, s.text) for s in sources] == [("n1", "the service runs")]
