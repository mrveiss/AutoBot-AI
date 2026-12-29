# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed KB search raises a typed error; ``[]`` only means "no matches" (#22373).

The retry test drives the live chain of #21799: the NPU leg's error fallback ->
``KnowledgeBase.search`` -> ``VectorSearchEngine`` (CPU) -> the embedding of the query.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest

import knowledge.vector_search_engine as vse
import npu_cpu_fallback
from autobot_shared.embedding_model import (
    SEARCH_FAILED_NOTE,
    PermanentEmbeddingError,
    SearchFailedError,
    TransientEmbeddingError,
    failed_search_note,
)
from knowledge.long_fact_embedding import embed_in_windows
from knowledge.search import SearchMixin
from knowledge.search_filters import SYSTEM_SCOPE
from npu_semantic_search import NPUSemanticSearch

_HIT = [{"content": "hit", "metadata": {"fact_id": "f1", "visibility": "public"}, "score": 0.9}]


class _KB(SearchMixin):
    """Real search chain; only the query embedding and the Chroma read are faked."""

    vector_store = object()
    vector_index = None

    def __init__(self, *failures: Exception) -> None:
        super().__init__()
        self.failures = list(failures)
        self.embeds = 0

    def ensure_initialized(self) -> None:
        """No-op: irrelevant to this path."""

    def redis_ready(self) -> bool:
        return False

    async def _execute_vector_search(self, query, similarity_top_k, filters=None):
        self.embeds += 1
        if self.failures:
            raise self.failures.pop(0)
        return list(_HIT)


@contextmanager
def _wired(kb: _KB):
    """A fresh real engine on its CPU leg, over the fake KB."""
    engine = vse.VectorSearchEngine()
    with (
        patch.object(vse, "_npu_enabled", return_value=False),
        patch.object(vse, "_gpu_available", return_value=False),
        patch(
            "knowledge.search_components.basic_vector_search.get_vector_search_engine", AsyncMock(return_value=engine)
        ),
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)),
    ):
        yield


async def _npu_fallback(kb: _KB):
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine.knowledge_base = kb
    return await engine._handle_search_error(RuntimeError("npu down"), "autobot", 5, None, 0.0)


@pytest.mark.asyncio
async def test_a_failed_search_raises_instead_of_returning_nothing():
    kb = _KB(*[TransientEmbeddingError("down")] * 5)
    with _wired(kb), pytest.raises(TransientEmbeddingError):
        await kb.search("autobot", top_k=5)


@pytest.mark.asyncio
async def test_the_cpu_fallback_retries_a_transient_failure_and_recovers(monkeypatch):
    monkeypatch.setattr(npu_cpu_fallback._POLICY, "base_delay", 0.0)
    kb = _KB(TransientEmbeddingError("blip"))
    with _wired(kb):
        results, metrics = await _npu_fallback(kb)
    assert [r.content for r in results] == ["hit"] and not metrics.error
    assert kb.embeds == 2


@pytest.mark.asyncio
async def test_a_permanent_failure_is_reported_in_metrics_without_a_retry(monkeypatch):
    monkeypatch.setattr(npu_cpu_fallback._POLICY, "base_delay", 0.0)
    kb = _KB(*[PermanentEmbeddingError("no such model")] * 5)
    with _wired(kb):
        results, metrics = await _npu_fallback(kb)
    assert results == [] and "no such model" in metrics.error
    assert kb.embeds == 2  # the engine's CPU leg, then its CPU fallback; the retry adds none


@pytest.mark.asyncio
async def test_a_transient_failure_in_the_npu_search_reaches_the_retry(monkeypatch):
    monkeypatch.setattr(npu_cpu_fallback._POLICY, "base_delay", 0.0)
    kb = _KB()
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine.knowledge_base = kb
    engine._generate_cache_key = lambda *_: "key"
    engine._get_cached_result = lambda _key: None
    engine._execute_search_pipeline = AsyncMock(side_effect=TransientEmbeddingError("blip"))
    with _wired(kb):
        results, metrics = await engine.search("autobot", similarity_top_k=5, principal=SYSTEM_SCOPE)
    assert [r.content for r in results] == ["hit"] and not metrics.error


@pytest.mark.asyncio
async def test_a_write_path_still_gets_the_empty_vector_it_records():
    embed = AsyncMock(side_effect=TransientEmbeddingError("down"))
    assert await embed_in_windows(embed, "short fact") == []


def test_the_model_is_told_the_search_failed():
    assert failed_search_note(SearchFailedError("x")) == SEARCH_FAILED_NOTE
    assert failed_search_note(RuntimeError("x")) == ""
