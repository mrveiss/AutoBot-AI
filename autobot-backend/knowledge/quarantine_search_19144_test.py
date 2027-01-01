# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The quarantine on the direct accelerated search, on cached results, on reverts, and the audit of its opt-out (#19144)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ssot_config import config
from knowledge import graph_bucket_visibility, ownership_index, write_scope
from knowledge.quarantine import (
    RESEARCH_QUARANTINE_FILTER,
    QuarantineAuditFailed,
    audit_quarantine_read,
    servable_unquarantined,
)
from knowledge.retrieval_invalidation import WRITE_ENTRY_POINTS
from knowledge.search_filters import SYSTEM_SCOPE
from knowledge.versioning import KEPT_ON_REVERT, VersioningMixin
from npu_semantic_search import NpuSearchResult, NPUSemanticSearch
from services.claim_verifier import ClaimVerifier
from services.knowledge_grounding_models import Claim, ClaimType, KBStatus
from utils.gpu_vector_search import GpuSearchResult, HybridVectorSearch

_HELD = {"fact_id": "held", "collection": config.research_quarantine_collection}


def _hybrid(lookup: dict) -> HybridVectorSearch:
    """An index holding three hits; the store can answer for the ids of *lookup* only."""
    collection = MagicMock()
    collection.get.return_value = {"ids": list(lookup), "documents": list(lookup), "metadatas": list(lookup.values())}
    hits = [GpuSearchResult(doc_id=d, score=0.9, distance=0.1) for d in ("good", "held", "unlooked")]
    search = HybridVectorSearch.__new__(HybridVectorSearch)
    search.chromadb = MagicMock(get_collection=MagicMock(return_value=collection))
    search.gpu_index = SimpleNamespace(index=SimpleNamespace(ntotal=3), search=AsyncMock(return_value=(hits, None)))
    metrics = SimpleNamespace(gpu_utilized=False, query_time_ms=1.0, backend_used=SimpleNamespace(value="faiss"))
    search.gpu_index.search.return_value = (hits, metrics)
    return search


@pytest.mark.asyncio
async def test_the_direct_accelerated_search_serves_only_hits_it_could_check(monkeypatch):
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine._generate_optimized_embedding = AsyncMock(return_value=([0.0], "cpu"))
    monkeypatch.setattr("npu_semantic_search.require_query_dim", lambda *_: None)
    engine.hybrid_search = _hybrid({"good": {"fact_id": "good"}, "held": _HELD})

    results, _ = await engine._search_hybrid_index("q", 5, None)

    assert [r.doc_id for r in results] == ["good"]


@pytest.mark.asyncio
async def test_a_result_cached_before_the_fact_was_quarantined_is_not_served():
    stored = {"fact_id": "f", "visibility": "system"}
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine.search_results_cache, engine.cache_ttl_seconds, engine.cache_max_size = {}, 300, 10
    engine.knowledge_base = None

    async def _pipeline(query, top_k, filters, start_time, cache_key):
        row = NpuSearchResult("text", dict(stored), 0.9, "f", "t", 0, "t")
        found = (servable_unquarantined([row]), engine._create_empty_metrics())
        engine._cache_result(cache_key, found)
        return found

    engine._execute_search_pipeline = _pipeline
    with patch("npu_search_scope.trusted_acl_epoch", AsyncMock(side_effect=["e1", "e2"])):
        before, _ = await engine.search("q", principal=SYSTEM_SCOPE)
        stored["collection"] = config.research_quarantine_collection
        after, _ = await engine.search("q", principal=SYSTEM_SCOPE)

    assert [r.doc_id for r in before] == ["f"] and after == []
    assert "KnowledgeBase.update_fact" in {e.qualname for e in WRITE_ENTRY_POINTS}  # the write that replaces it


@pytest.mark.asyncio
async def test_an_opt_out_read_is_refused_when_its_audit_row_is_not_committed():
    with (
        patch("services.audit.audit.record_committed", AsyncMock(return_value=False)),
        patch("services.audit.audit.emit", MagicMock()),
        pytest.raises(QuarantineAuditFailed),
    ):
        await audit_quarantine_read("someone", "kb.get_all_facts", ["f"])


@pytest.mark.asyncio
async def test_a_verified_claim_is_cached_per_access_epoch_and_not_without_one():
    verifier = ClaimVerifier(MagicMock())
    claim = Claim("A claim", ClaimType.FACTUAL, KBStatus.IN_KB, 0.9)
    redis = AsyncMock(get=AsyncMock(return_value=None))
    epochs = AsyncMock(side_effect=["e1", "e2", None])

    with (
        patch("services.claim_verifier.trusted_acl_epoch", epochs),
        patch("services.claim_verifier.get_async_redis_client", AsyncMock(return_value=redis)),
    ):
        for _ in range(3):
            await verifier.verify(claim, "alice")

    keys = [c.args[0] for c in redis.setex.await_args_list]
    assert len(keys) == 2 and keys[0] != keys[1]


@pytest.mark.asyncio
async def test_a_new_access_epoch_drops_what_an_earlier_one_cached():
    verifier = ClaimVerifier(MagicMock())
    claim = Claim("A claim", ClaimType.FACTUAL, KBStatus.IN_KB, 0.9)
    redis = AsyncMock(get=AsyncMock(return_value=None))

    with (
        patch("services.claim_verifier.trusted_acl_epoch", AsyncMock(side_effect=["e1", None, "e1", "e2"])),
        patch("services.claim_verifier.get_async_redis_client", AsyncMock(return_value=redis)),
    ):
        for _ in range(3):  # an unreadable epoch drops nothing
            await verifier.verify(claim, "alice")
        assert (redis.setex.await_count, verifier.get_stats()["cache_entries"]) == (1, 1)
        await verifier.verify(claim, "alice")

    assert (redis.setex.await_count, verifier.get_stats()["cache_entries"]) == (2, 1)


class _Versioned(VersioningMixin):
    """A revert over one recorded version; ``update_fact`` is watched."""

    def __init__(self, recorded: dict, current: dict | None = None) -> None:
        self._read_fact_for_write = AsyncMock(return_value=({"content": "old text"}, dict(current or {})))
        self.redis_client = MagicMock()
        self.redis_client.hget.return_value = None
        self.update_fact = AsyncMock(return_value={"status": "success"})
        version = {"version": 1, "content": "old text", "metadata": recorded}
        self.get_version = AsyncMock(return_value={"status": "success", "version": version})


_PROTECTED = {
    "visibility": "system",
    "owner_id": "other",
    "shared_with": ["x"],
    "board_id": "b",
    "collection": "general",
    "superseded_pending": False,
    "verification_status": "verified",
    "requires_human_review": False,
    "preserve": False,
    "source_connector_id": None,
    "category": "today",
    "category_id": "c1",
}


@pytest.mark.asyncio
async def test_a_revert_is_an_update_that_leaves_access_quarantine_and_review_state_alone():
    kb = _Versioned({**_PROTECTED, "title": "Old title"})

    result = await kb.revert_to_version("f", 1, created_by="alice")

    kb.update_fact.assert_awaited_once_with("f", content="old text", metadata={"title": "Old title"})
    assert result["status"] == "success" and result["reverted_to"] == 1
    assert kb.redis_client.lpush.call_count == 1  # the revert is recorded as a new version
    assert not [c for c in kb.redis_client.hset.call_args_list if "content" in c.kwargs.get("mapping", {})]


@pytest.mark.asyncio
async def test_the_version_a_revert_records_holds_no_credential_from_an_address():
    address = "https://user:hunter2@example.org/page"  # pragma: allowlist secret -- a sample
    kb = _Versioned({}, current={"source": address})

    await kb.revert_to_version("f", 1)

    assert "hunter2" not in str(kb.redis_client.lpush.call_args)


@pytest.mark.asyncio
async def test_the_version_a_revert_records_holds_the_metadata_the_entry_has_after_it():
    now = {"title": "Old title", "category": "today", "visibility": "private"}
    kb = _Versioned({"title": "Old title", "category": "then", "visibility": "system"}, current=now)

    await kb.revert_to_version("f", 1)

    assert json.loads(kb.redis_client.lpush.call_args.args[1])["metadata"] == now


@pytest.mark.asyncio
async def test_a_revert_that_happened_is_not_reported_as_failed_when_the_entry_cannot_be_read_again():
    kb = _Versioned({"title": "Old title"})
    kb._read_fact_for_write = AsyncMock(side_effect=ConnectionError("store down"))

    result = await kb.revert_to_version("f", 1)

    assert result["status"] == "success" and result["reverted_to"] == 1
    recorded = json.loads(kb.redis_client.lpush.call_args.args[1])
    assert (recorded["content"], recorded["metadata"]) == ("old text", {})


@pytest.mark.asyncio
async def test_a_revert_whose_update_fails_reports_it_and_records_no_version():
    kb = _Versioned({})
    kb.update_fact = AsyncMock(return_value={"status": "error", "message": "no"})

    assert await kb.revert_to_version("f", 1) == {"status": "error", "message": "no"}
    assert kb.redis_client.lpush.call_count == 0


def test_every_protected_key_the_write_guard_and_the_quarantine_name_stays_on_a_revert():
    named = (
        *write_scope._OWNERSHIP_FIELDS,
        *write_scope._CALLER_SCOPE_KEYS,
        *ownership_index.OWNERSHIP_KEYS,
        *ownership_index.OWNER_KEYS,
        *graph_bucket_visibility._TENANT_KEYS,
        *(key for clause in RESEARCH_QUARANTINE_FILTER["$and"] for key in clause),
    )

    assert not set(named) - KEPT_ON_REVERT
