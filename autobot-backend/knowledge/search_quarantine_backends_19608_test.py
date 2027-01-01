# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audited quarantine opt-out of a basic ``KB.search`` is honoured whichever backend is asked for (#19608).

The real engine, its real NPU and CPU adapters and the real gate run. The NPU engine stand-in withholds
quarantined facts as the real one does; the GPU stand-in reads a hit's metadata only under a ``where``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from knowledge import vector_search_engine as vse
from knowledge.backends.where_filter import matches_where
from knowledge.quarantine import servable_unquarantined
from knowledge.search_quarantine_19163_test import _SEARCH_AUDIT, _hits, _ids, _Store

_ENGINE = "knowledge.search_components.basic_vector_search.get_vector_search_engine"
_BACKENDS = [("npu", False), ("auto", True), ("gpu", False), ("cpu", False)]


def _matching(where) -> list:
    return [hit for hit in _hits() if not where or matches_where(hit["metadata"], where)]


class _FilteringStore(_Store):
    """The store behind the CPU leg: it applies the ``where`` it is given."""

    async def _execute_vector_search(self, query, similarity_top_k, filters=None):
        return _matching(filters)


async def _npu_search_store(**_asked):
    rows = [
        SimpleNamespace(content=h["content"], score=h["score"], metadata=h["metadata"], doc_id=h["node_id"])
        for h in _hits()
    ]
    return servable_unquarantined(rows), SimpleNamespace(error=None)


class _GPU:
    """A hit the GPU index names has no text or metadata until a ``where`` makes it read the store."""

    async def search(self, query, top_k, filters):
        return [
            vse.VectorSearchResult(
                text=h["content"] if filters else "",
                score=h["score"],
                metadata=h["metadata"] if filters else {},
                source=h["node_id"],
            )
            for h in _matching(filters)
        ]


def _engine() -> vse.VectorSearchEngine:
    engine = vse.VectorSearchEngine()
    engine._npu._engine = SimpleNamespace(search_store=_npu_search_store)
    engine._gpu = _GPU()
    return engine


async def _search(backend: str, npu_enabled: bool, **kwargs) -> list:
    store = _FilteringStore()
    with (
        patch(_ENGINE, AsyncMock(return_value=_engine())),
        patch("knowledge.get_knowledge_base", AsyncMock(return_value=store)),
        patch.object(vse, "_npu_enabled", return_value=npu_enabled),
    ):
        return await store.search("autobot", top_k=10, hardware_backend=backend, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(("backend", "npu_enabled"), _BACKENDS)
async def test_the_default_read_withholds_the_quarantined_fact(backend, npu_enabled):
    assert _ids(await _search(backend, npu_enabled)) == ["good"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("backend", "npu_enabled"), _BACKENDS)
async def test_the_opt_out_returns_the_quarantined_fact_and_is_audited(backend, npu_enabled):
    with patch(_SEARCH_AUDIT, AsyncMock(return_value=True)) as audit:
        results = await _search(backend, npu_enabled, include_quarantined=True, audit_actor="admin")

    assert _ids(results) == ["good", "held"]
    assert [r["content"] for r in results] == ["good", "held"]
    audit.assert_awaited_once_with("admin", "kb.search", ["held"])
