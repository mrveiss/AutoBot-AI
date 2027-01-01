# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""With embeddings down, chat still gets the keyword and documentation hits, and is told they are partial (#22373).

The real ``RAGService``, ``AdvancedRAGOptimizer`` and ``ChatKnowledgeService``; only the stores, the embedder
and the content firewall are faked.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from advanced_rag_optimizer import AdvancedRAGOptimizer, RAGMetrics, RankedResult
from autobot_shared.embedding_model import SearchFailedError, TransientEmbeddingError
from autobot_shared.partial_search import DEGRADED_KEY, PARTIAL_SEARCH_NOTE
from knowledge.platform_docs import PLATFORM_DOCS_GRANT
from knowledge.search_components.agentic_search import AgenticSearchConfig, AgenticSearchTool
from knowledge.search_filters import SYSTEM_SCOPE
from services.context_sufficiency import SufficiencyResult, SufficiencyVerdict
from services.knowledge.service import ChatKnowledgeService
from services.rag_config import RAGConfig
from services.rag_service import RAGService
from services.retrieval_contract import DEFAULT_PLAN
from tests.fixtures.rag_cache_fakes import make_semantic_cache, make_topic_cache

QUERY = "how do I restart the redis worker"
# SYSTEM_SCOPE reads non-private hits only, so both carry the platform visibility, as ingested documents do
FACT = {
    "content": "restart the redis worker with the service panel",
    "metadata": {"fact_id": "f1", "visibility": "system"},
}
DOC = {
    "content": "Redis worker operations guide",
    "file_path": "docs/redis.md",
    "section": "Workers",
    "score": 0.9,
    "metadata": dict(PLATFORM_DOCS_GRANT),
}


def _rag_service() -> RAGService:
    """A RAGService over the real optimizer, with the embeddings down."""
    down = AsyncMock(side_effect=TransientEmbeddingError("embeddings down"))
    optimizer = AdvancedRAGOptimizer()
    optimizer.kb = SimpleNamespace(search=down, get_all_facts=AsyncMock(return_value=[FACT]))
    optimizer._rerank_with_cross_encoder = AsyncMock(side_effect=lambda _q, results: results)
    svc = RAGService.__new__(RAGService)
    svc.config, svc._initialized, svc._cache, svc._cache_lock = RAGConfig(), True, {}, asyncio.Lock()
    svc._mesh_retriever, svc.optimizer = None, optimizer
    svc.kb_adapter = SimpleNamespace(kb=SimpleNamespace(ownership_manager=None), implementation_type="fake")
    svc.kb_adapter.search = down
    for name in ("_emit_ranked_feedback", "_record_retrieval_outcome"):
        setattr(svc, name, AsyncMock())
    svc._lookup_retrieval_pattern = AsyncMock(return_value=None)
    svc._filter_stale_chunks = AsyncMock(side_effect=lambda results: results)
    return svc


@pytest.fixture(autouse=True)
def _no_caches():
    """No readable ACL epoch, so no cache tier may answer."""
    with (
        patch("knowledge.acl_epoch.get_async_redis_client", new=AsyncMock(return_value=None)),
        patch("services.rag_cache_tiers.get_semantic_query_cache", new=AsyncMock(return_value=make_semantic_cache())),
        patch("services.rag_cache_tiers.get_topic_retrieval_cache", new=AsyncMock(return_value=make_topic_cache())),
    ):
        yield


@pytest.mark.asyncio
async def test_advanced_search_returns_the_keyword_hit_marked_degraded():
    results, metrics = await _rag_service().advanced_search(QUERY, principal=SYSTEM_SCOPE)

    assert [r.content for r in results] == [FACT["content"]]
    assert metrics.degraded is True and results[0].metadata[DEGRADED_KEY] is True


@pytest.mark.asyncio
async def test_chat_gets_the_keyword_hit_the_docs_hit_and_the_partial_note():
    chat = ChatKnowledgeService(_rag_service(), enable_doc_search=False)
    chat.doc_searcher = MagicMock(search=MagicMock(return_value=[DOC]))
    chat.doc_searcher.is_documentation_query.return_value = True
    unblocked = AsyncMock(side_effect=lambda context, **_: (False, context))

    with patch("services.knowledge.service.inspect_and_quarantine", new=unblocked):
        context, citations, *_ = await chat.conversation_aware_retrieve(
            QUERY, [], force_retrieval=True, enable_smart_categories=False, principal=SYSTEM_SCOPE
        )

    assert context.startswith(PARTIAL_SEARCH_NOTE)
    assert FACT["content"] in context and DOC["content"] in context
    assert [c["content"] for c in citations] == [FACT["content"], DOC["content"]]


@pytest.mark.asyncio
async def test_a_degraded_search_whose_only_docs_hit_is_stale_fails():
    svc = _rag_service()
    svc.optimizer.kb.get_all_facts = AsyncMock(return_value=[])
    stale = RankedResult(
        content="a page that is gone",
        metadata={**PLATFORM_DOCS_GRANT, "source": "autobot_docs", "file_path": "docs/gone.md"},
        semantic_score=0.9,
        keyword_score=0.0,
        hybrid_score=0.9,
        relevance_rank=1,
        source_path="docs/gone.md",
    )
    docs = SimpleNamespace(_initialized=True, search=AsyncMock(return_value=[stale]))
    svc._filter_stale_chunks = AsyncMock(side_effect=lambda found: [hit for hit in found if hit is not stale])

    with patch("services.knowledge.doc_indexer.get_doc_indexer_service", return_value=docs):
        with pytest.raises(SearchFailedError):
            await svc.advanced_search(QUERY, principal=SYSTEM_SCOPE)
    assert docs.search.await_count == 2, "the docs hit was found, and dropped as stale both times"


@pytest.mark.asyncio
async def test_chat_holds_only_the_semantic_hits_of_a_degraded_search_to_the_threshold():
    low = {"metadata": {DEGRADED_KEY: True}, "keyword_score": 0.1, "hybrid_score": 0.1}
    low |= {"relevance_rank": 1, "source_path": ""}
    keyword = RankedResult(content="keyword hit", semantic_score=0.0, **low)
    weak = RankedResult(content="weak semantic hit", semantic_score=0.1, **low)
    rag = SimpleNamespace(advanced_search=AsyncMock(return_value=([keyword, weak], RAGMetrics(degraded=True))))
    chat = ChatKnowledgeService(rag, enable_doc_search=False)

    _context, citations = await chat._search_filter_and_format("q", 5, 0.5, None, 0.0, SYSTEM_SCOPE)

    assert [c["content"] for c in citations] == ["keyword hit"]


@pytest.mark.asyncio
async def test_a_failed_agentic_pass_keeps_what_the_earlier_pass_found():
    scores = {"semantic_score": 0.9, "keyword_score": 0.0, "hybrid_score": 0.6}
    first = RankedResult(content="found first", metadata={}, relevance_rank=1, source_path="", **scores)
    rag = SimpleNamespace(advanced_search=AsyncMock(side_effect=[([first], RAGMetrics()), SearchFailedError("down")]))
    tool = AgenticSearchTool(rag, AgenticSearchConfig(max_search_iterations=2))
    tool._refine_query = AsyncMock(return_value="refined")
    again = SimpleNamespace(
        evaluate=AsyncMock(return_value=SufficiencyResult(SufficiencyVerdict.INSUFFICIENT, 0.1, "more"))
    )

    with patch("knowledge.search_components.agentic_search.get_context_sufficiency_evaluator", return_value=again):
        results, metrics = await tool.iterative_search("q", principal=SYSTEM_SCOPE)

    assert [r.content for r in results] == ["found first"] and metrics["iterations_run"] == 2
    assert results[0].metadata[DEGRADED_KEY] is True
    assert tool._format_results(results).startswith(PARTIAL_SEARCH_NOTE)


def _keyword_only(found: list) -> RAGService:
    """A RAGService whose own search is healthy and finds *found*."""
    svc = _rag_service()
    svc.optimizer.advanced_search = AsyncMock(return_value=(found, RAGMetrics()))
    return svc


def _broken_docs():
    docs = SimpleNamespace(search=AsyncMock(side_effect=SearchFailedError("documentation search failed")))
    return patch("services.knowledge.doc_indexer.get_doc_indexer_service", return_value=docs)


def _fact_hit() -> RankedResult:
    scores = {"semantic_score": 0.9, "keyword_score": 0.0, "hybrid_score": 0.9, "relevance_rank": 1}
    return RankedResult(content=FACT["content"], metadata=dict(FACT["metadata"]), source_path="", **scores)


@pytest.mark.asyncio
async def test_a_failing_docs_index_keeps_the_other_hits_marked_partial():
    with _broken_docs():
        results, metrics = await _keyword_only([_fact_hit()]).advanced_search(QUERY, principal=SYSTEM_SCOPE)

    assert [r.content for r in results] == [FACT["content"]]
    assert metrics.degraded is True and results[0].metadata[DEGRADED_KEY] is True


@pytest.mark.asyncio
async def test_a_failing_docs_index_with_nothing_else_is_a_failed_search():
    with _broken_docs(), pytest.raises(SearchFailedError):
        await _keyword_only([]).advanced_search(QUERY, principal=SYSTEM_SCOPE)


@pytest.mark.asyncio
async def test_a_partial_answer_is_not_cached_and_the_optimizer_metrics_are_not_changed():
    svc, metrics = _rag_service(), RAGMetrics()
    svc._store_in_semantic_cache, svc._store_in_topic_cache = AsyncMock(), AsyncMock()

    with _broken_docs():
        _, answered = await svc._finish_search(
            QUERY, [_fact_hit()], metrics, None, 5, SYSTEM_SCOPE, "scope", DEFAULT_PLAN
        )

    assert answered.degraded is True and metrics.degraded is False
    svc._store_in_semantic_cache.assert_not_awaited()
    svc._store_in_topic_cache.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_optimizer_error_after_retrieval_is_a_failed_search():
    optimizer = AdvancedRAGOptimizer()
    optimizer._retrieve_hybrid_results = AsyncMock(return_value=[])
    optimizer._diversify_and_rerank = AsyncMock(side_effect=ValueError("broken"))

    with pytest.raises(SearchFailedError):
        await optimizer.advanced_search("a query nothing has cached, after retrieval")


@pytest.mark.parametrize("broken", ["no_optimizer", "search_fails", "no_hit_left"])
@pytest.mark.asyncio
async def test_a_failed_search_is_not_returned_as_context_text(broken):
    svc = _rag_service()
    if broken == "no_optimizer":
        svc.initialize = AsyncMock(return_value=False)
    elif broken == "search_fails":
        svc.optimizer.advanced_search = AsyncMock(side_effect=ValueError("broken"))
    else:
        svc.optimizer.kb.get_all_facts = AsyncMock(return_value=[])

    with pytest.raises(SearchFailedError):
        await svc.get_optimized_context(QUERY, principal=SYSTEM_SCOPE)
