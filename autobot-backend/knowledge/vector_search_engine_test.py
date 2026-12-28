# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for knowledge.vector_search_engine — Issue #3828.

Covers:
- Hardware auto-selection logic (NPU > GPU > CPU)
- Forced hardware backend routing
- Search result standardization (VectorSearchResult dataclass)
- Reranker callable integration
- Fallback to CPU when primary backend raises
- Singleton factory returns the same instance
"""

from __future__ import annotations

import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Stub heavy dependencies before importing the engine
#
# #14240: these used to be bare ``sys.modules.setdefault`` calls that were never
# undone. They install *empty* module objects for real top-level packages
# (``services``, ``utils``, ``knowledge``, ``autobot_shared``), so once this file
# had been collected, any later test doing ``from services.x import y`` resolved
# against a shell with no ``__path__`` and failed. Because ``setdefault`` is a
# no-op when the real package is already imported, whether that happened at all
# depended on collection order — which is why the same suite produced different
# failures run to run.
#
# The stubs are now installed and removed in the same try/finally, at import
# time — see the block below for why a fixture is too late.
# ---------------------------------------------------------------------------

# Snapshot the module *objects*, not just the names. Restoring on names alone
# misses the case that actually leaked: this file deletes
# ``knowledge.vector_search_engine`` and re-imports it under the stubs, so the
# name was present both before and after while the object behind it changed.
# A name-only diff sees nothing to clean up and leaves the contaminated module
# cached for the next importer — which is exactly what the guard caught.
_SYS_MODULES_BEFORE = dict(sys.modules)


def _install_stub(name: str, module: types.ModuleType) -> None:
    """Install *module* under *name* only if nothing real is there yet."""
    if name not in sys.modules:
        sys.modules[name] = module


# The stubs exist only for the duration of the import below. ``vse`` binds its
# dependencies at import time and holds them directly afterwards, so nothing it
# needs lives in sys.modules once this block completes — and the tests import
# nothing lazily.
#
# #14240: this must be a try/finally at *import* time, not a fixture. A
# module-scoped fixture tears down after this file's tests have run, but other
# files are imported during collection long before that, and it is those imports
# that were picking up the stubs. That is why the first attempt still leaked.
try:
    # autobot_shared.ssot_config
    _ssot = types.ModuleType("autobot_shared.ssot_config")
    _feature = MagicMock()
    _feature.npu_enabled = True
    _autobot_cfg = MagicMock()
    _autobot_cfg.feature = _feature
    _ssot.config = _autobot_cfg
    _install_stub("autobot_shared", types.ModuleType("autobot_shared"))
    _install_stub("autobot_shared.ssot_config", _ssot)

    # knowledge (for CPUBackend)
    _knowledge_mod = types.ModuleType("knowledge")
    _install_stub("knowledge", _knowledge_mod)

    # npu_semantic_search (for NPUBackend)
    _npu_mod = types.ModuleType("npu_semantic_search")
    _install_stub("npu_semantic_search", _npu_mod)

    # utils.gpu_vector_search (for GPUBackend and _check_faiss_flags)
    _gpu_mod = types.ModuleType("utils.gpu_vector_search")
    _gpu_mod.FAISS_AVAILABLE = False
    _gpu_mod.faiss_gpu_available = lambda: False
    _gpu_mod.VectorSearchConfig = MagicMock()
    _gpu_mod.get_hybrid_vector_search = AsyncMock()
    _install_stub("utils", types.ModuleType("utils"))
    _install_stub("utils.gpu_vector_search", _gpu_mod)

    # knowledge.facts (legacy stub — no longer used by GPUBackend after #5105
    # but retained because other test paths may import the module name)
    _facts_mod = types.ModuleType("knowledge.facts")
    _facts_mod._generate_embedding_with_npu_fallback = AsyncMock(return_value=[0.1, 0.2, 0.3])
    _install_stub("knowledge.facts", _facts_mod)

    # services.npu_client (canonical NPU-fallback helper used by GPUBackend
    # after #5105 consolidation)
    _services_mod = types.ModuleType("services")
    _npu_client_mod = types.ModuleType("services.npu_client")
    _npu_client_mod.generate_embedding_with_fallback = AsyncMock(return_value=[0.1, 0.2, 0.3])
    _install_stub("services", _services_mod)
    _install_stub("services.npu_client", _npu_client_mod)

    # ---------------------------------------------------------------------------
    # Import after stubs are in place
    # ---------------------------------------------------------------------------

    # Reset module-level singleton and FAISS flags before import

    if "knowledge.vector_search_engine" in sys.modules:
        del sys.modules["knowledge.vector_search_engine"]

    import knowledge.vector_search_engine as vse  # noqa: E402
finally:
    # Drop anything added, and anything whose object was swapped. Swapped entries
    # are dropped rather than restored: the pre-existing object may itself have
    # been mid-import, and a fresh import is always correct where a stale object
    # may not be.
    for _name in sorted(set(sys.modules) - set(_SYS_MODULES_BEFORE), key=len, reverse=True):
        sys.modules.pop(_name, None)
    for _name, _before in _SYS_MODULES_BEFORE.items():
        if sys.modules.get(_name) is not _before:
            sys.modules.pop(_name, None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_engine_result(text="hello", score=0.9, metadata=None, source="doc1"):
    return vse.VectorSearchResult(text=text, score=score, metadata=metadata or {}, source=source)


def _cpu_backend_returning(results):
    """Return a _CPUBackend whose search always returns *results*."""
    backend = MagicMock()
    backend.search = AsyncMock(return_value=results)
    return backend


def _npu_backend_returning(results):
    backend = MagicMock()
    backend.search = AsyncMock(return_value=results)
    return backend


def _gpu_backend_returning(results):
    backend = MagicMock()
    backend.search = AsyncMock(return_value=results)
    return backend


# ---------------------------------------------------------------------------
# VectorSearchResult dataclass
# ---------------------------------------------------------------------------


class TestSearchResult:
    def test_defaults(self):
        r = vse.VectorSearchResult(text="hello", score=0.5)
        assert r.text == "hello"
        assert r.score == 0.5
        assert r.metadata == {}
        assert r.source == ""

    def test_explicit_fields(self):
        r = vse.VectorSearchResult(text="abc", score=0.8, metadata={"k": "v"}, source="fact-42")
        assert r.metadata["k"] == "v"
        assert r.source == "fact-42"


# ---------------------------------------------------------------------------
# Hardware selection
# ---------------------------------------------------------------------------


class TestHardwareSelection:
    """VectorSearchEngine._select_backend logic."""

    def _engine(self):
        engine = vse.VectorSearchEngine()
        engine._npu = MagicMock()
        engine._gpu = MagicMock()
        engine._cpu = MagicMock()
        return engine

    def test_explicit_npu(self):
        engine = self._engine()
        assert engine._select_backend("npu") is engine._npu

    def test_explicit_gpu(self):
        engine = self._engine()
        assert engine._select_backend("gpu") is engine._gpu

    def test_explicit_cpu(self):
        engine = self._engine()
        assert engine._select_backend("cpu") is engine._cpu

    def test_auto_prefers_npu_when_enabled(self):
        engine = self._engine()
        with (
            patch.object(vse, "_npu_enabled", return_value=True),
            patch.object(vse, "_gpu_available", return_value=True),
        ):
            assert engine._select_backend("auto") is engine._npu

    def test_auto_falls_to_gpu_when_npu_disabled(self):
        engine = self._engine()
        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=True),
        ):
            assert engine._select_backend("auto") is engine._gpu

    def test_auto_falls_to_cpu_when_neither_available(self):
        engine = self._engine()
        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            assert engine._select_backend("auto") is engine._cpu


# ---------------------------------------------------------------------------
# search() — result standardization
# ---------------------------------------------------------------------------


class TestSearchResultStandardization:
    @pytest.mark.asyncio
    async def test_returns_sorted_descending(self):
        engine = vse.VectorSearchEngine()
        unsorted = [
            _make_engine_result(text="low", score=0.3),
            _make_engine_result(text="high", score=0.9),
            _make_engine_result(text="mid", score=0.6),
        ]
        engine._cpu = _cpu_backend_returning(unsorted)
        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            results = await engine.search("query", top_k=10, hardware_backend="auto")
        assert [r.score for r in results] == [0.9, 0.6, 0.3]

    @pytest.mark.asyncio
    async def test_empty_query_returns_empty(self):
        engine = vse.VectorSearchEngine()
        results = await engine.search("   ", top_k=5)
        assert results == []

    @pytest.mark.asyncio
    async def test_correct_fields_forwarded(self):
        result = _make_engine_result(text="content", score=0.75, metadata={"cat": "test"}, source="fact-1")
        engine = vse.VectorSearchEngine()
        engine._npu = _npu_backend_returning([result])
        with patch.object(vse, "_npu_enabled", return_value=True):
            results = await engine.search("query")
        assert len(results) == 1
        assert results[0].text == "content"
        assert results[0].score == 0.75
        assert results[0].metadata == {"cat": "test"}
        assert results[0].source == "fact-1"

    @pytest.mark.asyncio
    async def test_filters_forwarded_to_backend(self):
        backend = MagicMock()
        backend.search = AsyncMock(return_value=[])
        engine = vse.VectorSearchEngine()
        engine._cpu = backend
        filters = {"category": "docs"}
        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            await engine.search("q", top_k=5, filters=filters)
        backend.search.assert_awaited_once_with(query="q", top_k=5, filters=filters)


# ---------------------------------------------------------------------------
# search() — reranking
# ---------------------------------------------------------------------------


class TestReranking:
    @pytest.mark.asyncio
    async def test_reranker_called_with_query_and_results(self):
        results = [_make_engine_result(score=0.8)]
        reranked = [_make_engine_result(score=0.95)]
        reranker = AsyncMock(return_value=reranked)

        engine = vse.VectorSearchEngine()
        engine._cpu = _cpu_backend_returning(results)

        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            out = await engine.search("q", reranker=reranker)

        reranker.assert_awaited_once()
        assert out[0].score == 0.95

    @pytest.mark.asyncio
    async def test_reranker_exception_does_not_propagate(self):
        """A failing reranker should be swallowed; original results returned."""
        results = [_make_engine_result(score=0.7)]
        reranker = AsyncMock(side_effect=RuntimeError("rerank failed"))

        engine = vse.VectorSearchEngine()
        engine._cpu = _cpu_backend_returning(results)

        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            out = await engine.search("q", reranker=reranker)

        assert len(out) == 1
        assert out[0].score == 0.7

    @pytest.mark.asyncio
    async def test_no_reranker_when_results_empty(self):
        reranker = AsyncMock()
        engine = vse.VectorSearchEngine()
        engine._cpu = _cpu_backend_returning([])

        with (
            patch.object(vse, "_npu_enabled", return_value=False),
            patch.object(vse, "_gpu_available", return_value=False),
        ):
            out = await engine.search("q", reranker=reranker)

        reranker.assert_not_awaited()
        assert out == []


# ---------------------------------------------------------------------------
# search() — CPU fallback on primary backend failure
# ---------------------------------------------------------------------------


class TestFallback:
    @pytest.mark.asyncio
    async def test_falls_back_to_cpu_on_npu_failure(self):
        npu_backend = MagicMock()
        npu_backend.search = AsyncMock(side_effect=RuntimeError("NPU unavailable"))
        cpu_result = [_make_engine_result(text="cpu_result", score=0.5)]
        cpu_backend = _cpu_backend_returning(cpu_result)

        engine = vse.VectorSearchEngine()
        engine._npu = npu_backend
        engine._cpu = cpu_backend

        with patch.object(vse, "_npu_enabled", return_value=True):
            results = await engine.search("query")

        cpu_backend.search.assert_awaited_once()
        assert results[0].text == "cpu_result"

    @pytest.mark.asyncio
    async def test_total_failure_raises_instead_of_returning_nothing(self):
        npu_backend = MagicMock()
        npu_backend.search = AsyncMock(side_effect=RuntimeError("NPU failed"))
        cpu_backend = MagicMock()
        cpu_backend.search = AsyncMock(side_effect=RuntimeError("CPU also failed"))

        engine = vse.VectorSearchEngine()
        engine._npu = npu_backend
        engine._cpu = cpu_backend

        with patch.object(vse, "_npu_enabled", return_value=True), pytest.raises(vse.SearchFailedError):
            await engine.search("query")


# ---------------------------------------------------------------------------
# Singleton factory
# ---------------------------------------------------------------------------


class TestSingleton:
    @pytest.mark.asyncio
    async def test_same_instance_returned_twice(self):
        # Reset singleton before test
        vse._instance = None
        e1 = await vse.get_vector_search_engine()
        e2 = await vse.get_vector_search_engine()
        assert e1 is e2

    @pytest.mark.asyncio
    async def test_instance_is_vector_search_engine(self):
        vse._instance = None
        e = await vse.get_vector_search_engine()
        assert isinstance(e, vse.VectorSearchEngine)
