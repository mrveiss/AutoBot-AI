# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for semantic duplicate guard on individual fact writes — Issue #3788.

Verifies that store_fact(near_match=True) skips near-duplicate content above the configured
threshold, allows content below threshold, and handles edge cases correctly.

No stubbing is needed: every module below imports for real (#13361).
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import knowledge.facts as facts_module
from knowledge.facts import FactsMixin
from knowledge.serving import STORE_CHROMA, clear_superseded
from tests.helpers._fake_kb import FactsFakeKB

# #13361: a block of eleven ``sys.modules.setdefault`` stubs used to sit here —
# llama_index.*, chromadb, redis, aioredis, knowledge.utils,
# services.content_fingerprint, services.npu_client — installed at import time
# and never removed. They never did anything for this file even before that:
# ``from knowledge.facts import FactsMixin`` ran three lines ABOVE them, so the
# import they claimed to protect had already completed. What they did do was
# escape, and their owner only became visible once the identical block in
# ``test_cleanup_endpoint.py`` (which sorts first and won the setdefault race)
# was removed in this same change.

_THRESHOLD = 0.92


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _chroma_result(distance: float, fact_id: str = "existing-001") -> dict:
    """Build a minimal ChromaDB query result dict with one hit."""
    return {
        "ids": [[fact_id]],
        "distances": [[distance]],
        "metadatas": [[{"fact_id": fact_id}]],
    }


def _empty_chroma_result() -> dict:
    return {"ids": [[]], "distances": [[]], "metadatas": [[]]}


# ---------------------------------------------------------------------------
# Tests: _find_duplicate()
# ---------------------------------------------------------------------------


class TestFindDuplicate:
    """Unit tests for FactsMixin._find_duplicate (#3788)."""

    @pytest.mark.asyncio
    async def test_above_threshold_returns_metadata(self):
        """Distance giving similarity >= threshold returns existing metadata."""
        # similarity = 1 - 0.10/2 = 0.95 >= 0.92
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(return_value=_chroma_result(distance=0.10, fact_id="dup-42"))
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch("knowledge.facts.asyncio.to_thread", side_effect=lambda f, *a, **k: f(*a, **k)),
        ):
            result = await kb._find_duplicate("duplicate content", threshold=_THRESHOLD)

        assert result is not None
        assert result.get("fact_id") == "dup-42"

    @pytest.mark.asyncio
    async def test_below_threshold_returns_none(self):
        """Distance giving similarity < threshold returns None."""
        # similarity = 1 - 0.30/2 = 0.85 < 0.92
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(return_value=_chroma_result(distance=0.30, fact_id="not-dup"))
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch("knowledge.facts.asyncio.to_thread", side_effect=lambda f, *a, **k: f(*a, **k)),
        ):
            result = await kb._find_duplicate("distinct content", threshold=_THRESHOLD)

        assert result is None

    @pytest.mark.asyncio
    async def test_no_vector_store_returns_none(self):
        """If vector_store is None the guard is skipped and returns None."""
        kb = FactsFakeKB(vector_store=None)
        result = await kb._find_duplicate("some content", threshold=_THRESHOLD)
        assert result is None

    @pytest.mark.asyncio
    async def test_chroma_error_returns_none(self):
        """ChromaDB query failure is swallowed and returns None (graceful degradation)."""
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(side_effect=RuntimeError("chroma down"))
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch("knowledge.facts.asyncio.to_thread", side_effect=lambda f, *a, **k: f(*a, **k)),
        ):
            result = await kb._find_duplicate("any content", threshold=_THRESHOLD)

        assert result is None

    @pytest.mark.asyncio
    async def test_empty_results_returns_none(self):
        """Empty ChromaDB result set produces no false positive."""
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(return_value=_empty_chroma_result())
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch("knowledge.facts.asyncio.to_thread", side_effect=lambda f, *a, **k: f(*a, **k)),
        ):
            result = await kb._find_duplicate("brand new content", threshold=_THRESHOLD)

        assert result is None


# ---------------------------------------------------------------------------
# Tests: store_fact() integration
# ---------------------------------------------------------------------------


class TestStoreFact:
    """Integration tests for store_fact() duplicate guard (#3788)."""

    def _make_config_mock(self):
        cfg = MagicMock()
        cfg.cache.l2.kb_dedup_threshold = _THRESHOLD
        return cfg

    def _make_kb(self, chroma_distance: float, fact_id: str = "existing-001"):
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(return_value=_chroma_result(distance=chroma_distance, fact_id=fact_id))
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)
        kb.redis_client.get = MagicMock(return_value=None)
        kb.redis_client.exists = MagicMock(return_value=False)
        kb.redis_client.hset = MagicMock()
        kb.redis_client.set = MagicMock()
        kb.redis_client.sadd = MagicMock()
        kb._aioredis_client.get = AsyncMock(return_value=None)
        return kb

    @pytest.mark.asyncio
    async def test_near_duplicate_above_threshold_is_skipped(self):
        """store_fact with near-duplicate content returns existing ID without writing."""
        kb = self._make_kb(chroma_distance=0.10)  # sim=0.95 > 0.92

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch(
                "knowledge.facts.asyncio.to_thread",
                side_effect=lambda f, *a, **k: f(*a, **k),
            ),
            patch("autobot_shared.ssot_config.config", self._make_config_mock()),
        ):
            result = await kb.store_fact(
                "This is a near-duplicate fact", metadata={"category": "test"}, near_match=True
            )

        assert result["status"] == "duplicate"
        assert result["fact_id"] == "existing-001"

    @pytest.mark.asyncio
    async def test_distinct_content_below_threshold_writes_normally(self):
        """store_fact with distinct content (similarity < threshold) proceeds to write."""
        kb = self._make_kb(chroma_distance=0.30)  # sim=0.85 < 0.92

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch(
                "knowledge.facts.asyncio.to_thread",
                side_effect=lambda f, *a, **k: f(*a, **k),
            ),
            patch("autobot_shared.ssot_config.config", self._make_config_mock()),
            patch.object(FactsMixin, "_vectorize_fact_in_chromadb", new=AsyncMock()),
            patch.object(FactsMixin, "_project_fact_to_redis", new=AsyncMock()),
            # #15663: the durable row is written before the projections, and
            # these tests exercise deduplication rather than persistence.
            patch("knowledge.fact_store.persist_fact", new=AsyncMock()),
            # Redis reports no hash, so the dedup lookup falls through to the
            # durable index; without this the result would depend on whatever
            # rows the developer's database happens to hold.
            patch("knowledge.fact_store.facts_for_content_hash", new=AsyncMock(return_value=[])),
        ):
            result = await kb.store_fact("Completely different content", metadata={"category": "test"}, near_match=True)

        assert result["status"] == "success"
        assert "fact_id" in result

    @pytest.mark.asyncio
    async def test_exact_duplicate_hash_blocked_before_semantic(self):
        """Exact hash duplicate is caught before the semantic check fires."""
        # Semantic check would NOT trigger (high distance)
        kb = self._make_kb(chroma_distance=1.0)

        exact_content = "Exact same content"

        def fake_redis_get(key):
            if b"content_hash:" in key if isinstance(key, bytes) else "content_hash:" in key:
                return b"hash-matched-id"
            return None

        kb.redis_client.get = MagicMock(side_effect=fake_redis_get)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch(
                "knowledge.facts.asyncio.to_thread",
                side_effect=lambda f, *a, **k: f(*a, **k),
            ),
            patch("autobot_shared.ssot_config.config", self._make_config_mock()),
        ):
            result = await kb.store_fact(exact_content, metadata={})

        assert result["status"] == "duplicate"
        assert result["fact_id"] == "hash-matched-id"

    async def _store_exact_duplicate_of(self, metadata: dict):
        """store_fact of content whose exact hash names ``old-1``, whose stored hash holds *metadata*."""
        kb = self._make_kb(chroma_distance=1.0)
        kb.redis_client.get = MagicMock(return_value=b"old-1")
        kb.redis_client.hgetall = MagicMock(return_value={b"content": b"x", b"metadata": json.dumps(metadata).encode()})
        kb.update_fact = AsyncMock(return_value={"status": "success"})
        persist = AsyncMock()
        with (
            patch.object(
                facts_module, "_generate_embedding_with_npu_fallback", new=AsyncMock(return_value=[0.1] * 768)
            ),
            patch("knowledge.facts.asyncio.to_thread", side_effect=lambda f, *a, **k: f(*a, **k)),
            patch("autobot_shared.ssot_config.config", self._make_config_mock()),
            patch("knowledge.fact_store.persist_fact", new=persist),
        ):
            result = await kb.store_fact("Exact same content", metadata={})
        return result, kb, persist

    @pytest.mark.asyncio
    async def test_exact_duplicate_of_a_superseded_fact_serves_it_again(self):
        """#22617: the duplicate answer stands, and the fact's pending-removal mark is cleared."""
        result, kb, persist = await self._store_exact_duplicate_of({"superseded_pending": "True"})
        assert result["status"] == "duplicate" and result["fact_id"] == "old-1"
        kb.update_fact.assert_awaited_once_with("old-1", metadata=clear_superseded(STORE_CHROMA), touch=False)
        persist.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_exact_duplicate_of_a_live_fact_does_not_rewrite_it(self):
        result, kb, _ = await self._store_exact_duplicate_of({"category": "docs"})
        assert result["status"] == "duplicate"
        kb.update_fact.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_empty_kb_no_false_positive(self):
        """Empty ChromaDB (no prior facts) does not produce a false duplicate."""
        chroma_collection = MagicMock()
        chroma_collection.query = MagicMock(return_value=_empty_chroma_result())
        vector_store = MagicMock()
        vector_store._collection = chroma_collection
        kb = FactsFakeKB(vector_store=vector_store)
        kb.redis_client.get = MagicMock(return_value=None)
        kb.redis_client.hset = MagicMock()
        kb.redis_client.set = MagicMock()
        kb.redis_client.sadd = MagicMock()
        kb._aioredis_client.get = AsyncMock(return_value=None)

        with (
            patch.object(
                facts_module,
                "_generate_embedding_with_npu_fallback",
                new=AsyncMock(return_value=[0.1] * 768),
            ),
            patch(
                "knowledge.facts.asyncio.to_thread",
                side_effect=lambda f, *a, **k: f(*a, **k),
            ),
            patch("autobot_shared.ssot_config.config", self._make_config_mock()),
            patch.object(FactsMixin, "_vectorize_fact_in_chromadb", new=AsyncMock()),
            patch.object(FactsMixin, "_project_fact_to_redis", new=AsyncMock()),
            # #15663: the durable row is written before the projections, and
            # these tests exercise deduplication rather than persistence.
            patch("knowledge.fact_store.persist_fact", new=AsyncMock()),
            # Redis reports no hash, so the dedup lookup falls through to the
            # durable index; without this the result would depend on whatever
            # rows the developer's database happens to hold.
            patch("knowledge.fact_store.facts_for_content_hash", new=AsyncMock(return_value=[])),
        ):
            result = await kb.store_fact("Brand new fact", metadata={}, near_match=True)

        assert result["status"] == "success"
