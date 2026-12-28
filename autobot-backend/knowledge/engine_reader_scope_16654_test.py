# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16654: the NPU search engine, its search route, the GPU search and the claim classifier read as their caller."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai_hardware_accelerator import AIHardwareAccelerator
from api import search as search_api
from api.schemas_knowledge import NPUSearchRequest
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import SYSTEM_SCOPE, kb_principal
from npu_semantic_search import NpuSearchResult, NPUSemanticSearch
from services.claim_classifier import ClaimClassifier

_PRIVATE = {"owner_id": "a", "visibility": "private"}
_SHARED_BY_ALL = {"owner_id": "a", "visibility": "system"}
_A, _B = {"user_id": "a"}, {"user_id": "b"}


@pytest.fixture(autouse=True)
def _trusted_epoch(monkeypatch):
    monkeypatch.setattr("npu_search_scope.trusted_acl_epoch", AsyncMock(return_value="e1"))


def _rows() -> list:
    return [
        NpuSearchResult(
            content=name,
            metadata=dict(meta),
            score=0.9,
            doc_id=name,
            device_used="t",
            processing_time_ms=0,
            embedding_model="t",
        )
        for name, meta in (("private", _PRIVATE), ("system", _SHARED_BY_ALL))
    ]


def _engine() -> NPUSemanticSearch:
    """The real engine, cache included; only the store read is faked."""
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine.search_results_cache, engine.cache_ttl_seconds, engine.cache_max_size = {}, 300, 10
    engine.knowledge_base = SimpleNamespace(ownership_manager=KnowledgeOwnership(None))

    async def _pipeline(query, top_k, filters, start_time, cache_key):
        found = (_rows(), engine._create_empty_metrics())
        engine._cache_result(cache_key, found)
        return found

    engine._execute_search_pipeline = _pipeline
    return engine


async def _names(engine, principal) -> list:
    results, metrics = await engine.search("q", principal=principal)
    assert metrics.total_documents_searched == len(results)
    return [r.content for r in results]


@pytest.mark.asyncio
async def test_a_private_fact_reaches_its_owner_only_whoever_searched_first():
    engine = _engine()
    assert await _names(engine, kb_principal(_A)) == ["private", "system"]
    assert await _names(engine, kb_principal(_B)) == ["system"]
    assert await _names(engine, SYSTEM_SCOPE) == ["system"]
    assert await _names(engine, kb_principal(_A)) == ["private", "system"]  # from the cache


@pytest.mark.asyncio
async def test_batch_search_filters_for_its_reader():
    engine = _engine()
    await engine.search("q", principal=kb_principal(_B))  # caches the query for B
    ((results, _),) = await engine.batch_search(["q"], principal=kb_principal(_B))
    assert [r.content for r in results] == ["system"]


@pytest.mark.asyncio
async def test_a_search_with_no_principal_is_refused():
    with pytest.raises(ValueError):
        await _engine().search("q", principal=None)


@pytest.mark.asyncio
async def test_the_search_route_reads_as_the_caller_and_audits_an_admin():
    engine, audit = _engine(), AsyncMock(return_value=True)
    with (
        patch.object(search_api, "get_npu_search_engine", AsyncMock(return_value=engine)),
        patch("knowledge.search_filters.audit_admin_read", audit),
    ):
        request = NPUSearchRequest(query="q")
        other = await search_api.semantic_search(request, _B)
        admin = await search_api.semantic_search(request, {"user_id": "c", "role": "admin"})
    assert [r["content"] for r in other.results] == ["system"]
    assert [r["content"] for r in admin.results] == ["private", "system"]
    audit.assert_awaited_once()


def _kb() -> SimpleNamespace:
    hits = [
        {"content": name, "metadata": dict(meta), "score": 0.9, "node_id": name}
        for name, meta in (("private", _PRIVATE), ("system", _SHARED_BY_ALL))
    ]
    return SimpleNamespace(search=AsyncMock(return_value=hits), ownership_manager=KnowledgeOwnership(None))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "principal, seen", [(None, ["system"]), (kb_principal(_B), ["system"]), (kb_principal(_A), ["private", "system"])]
)
async def test_the_gpu_search_reads_as_its_principal(principal, seen):
    accelerator = AIHardwareAccelerator.__new__(AIHardwareAccelerator)
    with patch("knowledge_base_factory.get_knowledge_base_or_none", AsyncMock(return_value=_kb())):
        out = await accelerator._gpu_semantic_search({"query": "q", "principal": principal})
    assert [r["content"] for r in out["search_results"]] == seen


@pytest.mark.asyncio
async def test_the_claim_classifier_reads_as_its_principal():
    classifier = ClaimClassifier(_kb())
    read = classifier._search_knowledge_base
    assert [r["content"] for r in await read("claim")] == ["system"]
    assert [r["content"] for r in await read("claim", kb_principal(_B))] == ["system"]
    assert [r["content"] for r in await read("claim", kb_principal(_A))] == ["private", "system"]


@pytest.mark.asyncio
async def test_a_claim_is_read_afresh_after_the_access_epoch_changes(monkeypatch):
    """A reading made before a change of access is not served after it."""
    stored, epoch, kb = {}, AsyncMock(), SimpleNamespace(search=AsyncMock(return_value=[]))
    monkeypatch.setattr("services.claim_classifier.trusted_acl_epoch", epoch)
    classifier = ClaimClassifier(kb)
    classifier._initialized = True
    classifier._redis_client = SimpleNamespace(
        get=AsyncMock(side_effect=stored.get),
        setex=AsyncMock(side_effect=lambda key, _ttl, text: stored.update({key: text})),
    )

    reads = []
    for value in ("e1", "e1", "e2", None, None):
        epoch.return_value = value
        await classifier.classify("The service is running")
        reads.append(kb.search.await_count)

    assert reads == [1, 1, 2, 3, 4]  # with no trusted epoch nothing is served from the cache or stored
    assert len(stored) == 2
