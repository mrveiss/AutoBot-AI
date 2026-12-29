# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16654: revocation and the engine cache, over-fetch, cross-modal reads, the code search tier, metadata sync."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.npu_code_search_agent import NPUCodeSearchAgent
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import SYSTEM_SCOPE, KbReader, kb_principal
from knowledge.vector_metadata_sync import update_fact_rows
from npu_semantic_search import MultiModalSearchResult, NpuSearchResult, NPUSemanticSearch

_A, _B = kb_principal({"user_id": "a"}), kb_principal({"user_id": "b"})
_PRIVATE = {"owner_id": "a", "visibility": "private", "fact_id": "fact-p"}
_SYSTEM = {"owner_id": "a", "visibility": "system", "fact_id": "fact-s"}


def _row(name: str, meta: dict) -> NpuSearchResult:
    return NpuSearchResult(
        content=name,
        metadata=dict(meta),
        score=0.9,
        doc_id=f"chunk-{name}",
        device_used="t",
        processing_time_ms=0,
        embedding_model="t",
    )


def _engine(store: list) -> NPUSemanticSearch:
    """The real engine, cache included; *store* holds (name, metadata) and is read with the asked top_k."""
    engine = NPUSemanticSearch.__new__(NPUSemanticSearch)
    engine.search_results_cache, engine.cache_ttl_seconds, engine.cache_max_size = {}, 300, 10
    engine.knowledge_base = SimpleNamespace(ownership_manager=KnowledgeOwnership(None))

    async def _pipeline(query, top_k, filters, start_time, cache_key):
        found = ([_row(n, m) for n, m in store[:top_k]], engine._create_empty_metrics())
        engine._cache_result(cache_key, found)
        return found

    engine._execute_search_pipeline = _pipeline
    return engine


def _epoch(*values):
    return patch("npu_search_scope.trusted_acl_epoch", AsyncMock(side_effect=list(values)))


async def _names(engine, principal, top_k=10) -> list:
    results, _ = await engine.search("q", similarity_top_k=top_k, principal=principal)
    return [r.content for r in results]


@pytest.mark.asyncio
async def test_a_revocation_is_seen_on_the_next_search_not_after_the_ttl():
    store = [("doc", {"owner_id": "a", "visibility": "system"})]
    engine = _engine(store)
    with _epoch("e1", "e2"):
        assert await _names(engine, _B) == ["doc"]
        store[0] = ("doc", {"owner_id": "a", "visibility": "private"})
        assert await _names(engine, _B) == []


@pytest.mark.asyncio
async def test_without_a_trusted_epoch_nothing_is_cached():
    engine = _engine([("doc", _SYSTEM)])
    with _epoch(None):
        await _names(engine, _B)
    assert engine.search_results_cache == {}


@pytest.mark.asyncio
async def test_rows_the_reader_may_not_read_do_not_use_up_top_k():
    engine = _engine([("private", _PRIVATE), ("system", _SYSTEM)])
    with _epoch("e1"):
        assert await _names(engine, _B, top_k=1) == ["system"]


@pytest.mark.asyncio
async def test_an_admin_audit_names_fact_ids_and_only_what_is_returned():
    engine = _engine([("private", _PRIVATE), ("system", _SYSTEM)])
    audit = AsyncMock(return_value=True)
    with _epoch("e1"), patch("knowledge.search_filters.audit_admin_read", audit):
        assert await _names(engine, KbReader(_B, is_admin=True), top_k=1) == ["private"]
    assert audit.await_args.args[1]["fact_ids"] == ["fact-p"]


@pytest.mark.asyncio
async def test_cross_modal_matches_are_filtered_for_the_reader():
    engine = _engine([])
    rows = [
        MultiModalSearchResult(content=n, modality="text", metadata=dict(m), score=0.9, doc_id=n)
        for n, m in (("private", _PRIVATE), ("unowned", {}), ("system", _SYSTEM))
    ]
    engine._cross_modal_store = AsyncMock(return_value={"text": rows})
    seen = {}
    for name, who in (("a", _A), ("b", _B)):
        found = await engine.cross_modal_search("q", "text", principal=who)
        seen[name] = [r.content for r in found["text"]]
    assert seen == {"a": ["private", "system"], "b": ["system"]}


def _agent() -> NPUCodeSearchAgent:
    agent = NPUCodeSearchAgent.__new__(NPUCodeSearchAgent)
    agent.logger, agent.npu_available = MagicMock(), False
    agent._search_code_embeddings = AsyncMock(side_effect=RuntimeError("code index down"))
    agent._ensure_search_engine_initialized = AsyncMock()
    agent._fallback_word_matching = AsyncMock(return_value=["word match"])
    return agent


@pytest.mark.asyncio
async def test_the_code_search_tier_reads_as_the_caller():
    agent = _agent()
    agent._run_npu_semantic_search = AsyncMock(return_value=["kb"])
    assert await agent._execute_search_by_type("q", "semantic", None, 5, "src", _A) == ["kb"]
    assert agent._run_npu_semantic_search.await_args.args[-1] is _A


@pytest.mark.asyncio
async def test_an_empty_knowledge_base_tier_falls_to_word_matching():
    agent = _agent()
    agent._run_npu_semantic_search = AsyncMock(return_value=[])
    assert await agent._search_semantic("q", None, 5, "src", _A) == ["word match"]


@pytest.mark.asyncio
async def test_a_cached_code_search_is_not_shared_between_readers():
    agent, cache = _agent(), {}
    agent.cache_ttl, agent.search_cache_prefix, agent._npu_by_source = 60, "p:", {}
    agent.stats, agent.index_prefix = SimpleNamespace(npu_acceleration_used=False), "i:"
    agent.redis_client = SimpleNamespace(get=cache.get, setex=lambda key, _ttl, value: cache.__setitem__(key, value))
    agent._execute_search_by_type = AsyncMock(return_value=[])
    with patch("agents.npu_code_search_reader.trusted_acl_epoch", AsyncMock(return_value="e1")):
        await agent.search_code("q", source_id="src", principal=_A)
        await agent.search_code("q", source_id="src", principal=_B)
        await agent.search_code("q", source_id="src", principal=SYSTEM_SCOPE)
    assert agent._execute_search_by_type.await_count == 3 and len(cache) == 3


class _Rows:
    """The fact's row under the fact id, one of its rows under another id, and two rows of other facts."""

    def __init__(self) -> None:
        node = json.dumps({"metadata": {"visibility": "system"}, "text": ""})
        other = {"visibility": "private", "document_id": "fact-1", "_node_content": node}
        self.rows = {
            "fact-1": {"fact_id": "fact-1", "visibility": "system"},
            "uuid-1": {"fact_id": "fact-1", "visibility": "system", "_node_content": node},
            "fact-1:chunk:1": {**other, "fact_id": "fact-1:chunk:1", "owner_id": "a"},
            "uuid-2": {**other, "owner_id": "b"},
        }
        self.texts = {row_id: f"text of {row_id}" for row_id in self.rows}

    def get(self, ids=None, where=None, include=None, limit=None, offset=0):
        if ids is None:
            clauses = [pair for clause in where.get("$or", [where]) for pair in clause.items()]
            ids = [i for i, meta in self.rows.items() if any(meta.get(k) == v for k, v in clauses)]
        found = [i for i in ids if i in self.rows][offset:][:limit]
        return {"ids": found, "metadatas": [dict(self.rows[i]) for i in found]}

    def update(self, ids, metadatas):
        for row_id, meta in zip(ids, metadatas):
            self.rows[row_id].update(meta)


def test_a_metadata_change_reaches_every_row_of_the_fact_and_its_node_copy():
    collection = _Rows()
    update_fact_rows(collection, "fact-1", {"visibility": "private"})
    assert [collection.rows[i]["visibility"] for i in ("fact-1", "uuid-1")] == ["private", "private"]
    assert json.loads(collection.rows["uuid-1"]["_node_content"])["metadata"]["visibility"] == "private"


def test_rows_beyond_the_first_page_are_written_too(monkeypatch):
    monkeypatch.setattr("knowledge.vector_metadata_sync.METADATA_PAGE_SIZE", 1)
    collection = _Rows()
    update_fact_rows(collection, "fact-1", {"visibility": "private"})
    assert [collection.rows[i]["visibility"] for i in ("fact-1", "uuid-1")] == ["private", "private"]


def test_another_facts_row_that_names_this_fact_as_its_document_stays_unchanged():
    collection = _Rows()
    others = ("fact-1:chunk:1", "uuid-2")
    before = {i: (collection.texts[i], dict(collection.rows[i])) for i in others}
    update_fact_rows(collection, "fact-1", {"visibility": "system", "owner_id": "c", "fact_id": "fact-1"})
    assert {i: (collection.texts[i], collection.rows[i]) for i in others} == before


@pytest.mark.asyncio
async def test_a_batch_reads_the_epoch_once():
    engine, epoch = _engine([]), AsyncMock(return_value="e1")
    cached = ([], engine._create_empty_metrics())
    for query in ("a", "b", "c"):
        engine._cache_result(engine._generate_cache_key(query, 5, None, "r|e1"), cached)
    with patch("npu_search_scope.trusted_acl_epoch", epoch):
        assert await engine._batch_store(["a", "b", "c"], 5, None, False, "r") == [cached] * 3
    assert epoch.await_count == 1
