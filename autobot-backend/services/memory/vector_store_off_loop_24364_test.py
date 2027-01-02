# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vector store clients are synchronous: their calls run off the event loop (#24364)."""

from __future__ import annotations

import asyncio
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.memory import milvus_provider


def _milvus(monkeypatch, has_collection):
    """A stand-in for the outside store's client library; the provider itself is real."""

    class _Client:
        def __init__(self, **_kwargs):
            pass

        def has_collection(self, _name, **_kwargs):
            return has_collection()

    monkeypatch.setitem(sys.modules, "pymilvus", SimpleNamespace(MilvusClient=_Client))
    return milvus_provider.MilvusMemoryProvider()


@pytest.mark.asyncio
async def test_another_task_makes_progress_while_the_milvus_setup_waits(monkeypatch):
    released, answered = threading.Event(), []
    provider = _milvus(monkeypatch, lambda: answered.append(released.wait(2)) or True)

    async def other_task():
        released.set()

    await asyncio.gather(provider.initialize(), other_task())

    assert answered == [True], "the setup held the event loop while it waited"
    assert provider.client is not None


@pytest.mark.asyncio
async def test_the_milvus_setup_wait_is_bounded(monkeypatch):
    released = threading.Event()
    timeouts = SimpleNamespace(http=0.05, health_check=0.05)
    monkeypatch.setattr(milvus_provider, "config", SimpleNamespace(timeout=timeouts))
    provider = _milvus(monkeypatch, lambda: released.wait(2))

    try:
        with pytest.raises(asyncio.TimeoutError):
            await provider.initialize()
        assert provider.client is None
    finally:
        released.set()


@pytest.mark.asyncio
async def test_a_missing_milvus_client_library_is_said_once_and_raised(monkeypatch):
    monkeypatch.setitem(sys.modules, "pymilvus", None)  # its import raises ImportError
    said = MagicMock()
    monkeypatch.setattr(milvus_provider.logger, "error", said)
    provider = milvus_provider.MilvusMemoryProvider()

    with pytest.raises(ImportError):
        await provider.initialize()

    assert provider.client is None
    (call,) = said.call_args_list
    assert "pymilvus not installed" in call.args[0]


def _noting(seen: list, value):
    """A synchronous store call that records whether it ran on another thread than the loop's."""
    loop_thread = threading.get_ident()

    def call(*_args, **_kwargs):
        seen.append(threading.get_ident() != loop_thread)
        return value

    return call


@pytest.mark.asyncio
async def test_the_milvus_health_check_runs_off_the_loop(monkeypatch):
    seen: list = []
    provider = _milvus(monkeypatch, _noting(seen, True))
    await provider.initialize()

    assert await provider.health_check() is True
    assert seen == [True, True]


@pytest.mark.asyncio
async def test_the_chromadb_http_client_is_built_off_the_loop(monkeypatch):
    import chromadb

    from utils import async_chromadb_client

    seen: list = []
    monkeypatch.setattr(async_chromadb_client, "_CHROMADB_HOST", "store-host")
    monkeypatch.setattr(async_chromadb_client, "_async_client_cache", {})
    monkeypatch.setattr(chromadb, "HttpClient", _noting(seen, MagicMock()))

    await async_chromadb_client.get_async_chromadb_client()

    assert seen == [True]


@pytest.mark.parametrize("host", ["store-host", ""], ids=["server", "local"])
@pytest.mark.asyncio
async def test_two_first_callers_get_the_one_chromadb_client_that_is_built(monkeypatch, host):
    import chromadb

    from utils import async_chromadb_client, chromadb_client

    monkeypatch.setattr(async_chromadb_client, "_CHROMADB_HOST", host)
    monkeypatch.setattr(async_chromadb_client, "_async_client_cache", {})
    built, entered, release = [], threading.Event(), threading.Event()

    def build(*_args, **_kwargs):
        built.append(MagicMock())
        entered.set()
        release.wait(2)
        return built[-1]

    monkeypatch.setattr(chromadb, "HttpClient", build)
    monkeypatch.setattr(chromadb_client, "get_chromadb_client", build)

    callers = [asyncio.create_task(async_chromadb_client.get_async_chromadb_client()) for _ in range(2)]
    try:
        assert await asyncio.to_thread(entered.wait, 2)  # both asked before the first client is there
    finally:
        release.set()
    first, second = await asyncio.gather(*callers)

    assert first is second
    assert len(built) == 1


@pytest.mark.asyncio
async def test_knowledge_stats_count_vectors_off_the_loop():
    from knowledge.stats import StatsMixin

    seen: list = []
    collection = SimpleNamespace(count=_noting(seen, 3))
    base = SimpleNamespace(
        vector_store=SimpleNamespace(_collection=collection),
        chromadb_collection="docs",
        chromadb_path="store",
        _get_all_stats=AsyncMock(return_value={}),
        _set_initial_counters=AsyncMock(),
        _count_actual_facts=AsyncMock(return_value=0),
        _stats_key="stats",
        redis_ready=lambda: True,
        redis=lambda: SimpleNamespace(exists=AsyncMock(return_value=0)),
    )
    stats: dict = {}

    await StatsMixin._get_chromadb_stats(base, stats)
    assert await StatsMixin._get_counts_with_fallback(base) == (0, 3)
    await StatsMixin._initialize_stats_counters(base)
    assert await StatsMixin._count_actual_vectors(base) == 3

    assert stats["indexed_documents"] == 3
    assert seen == [True, True, True, True]


@pytest.mark.asyncio
async def test_code_collection_stats_count_off_the_loop():
    from npu_semantic_search import NPUSemanticSearch

    seen: list = []
    engine = SimpleNamespace(
        chroma_client=object(),
        collections={"code": SimpleNamespace(count=_noting(seen, 2))},
        collection_names={"code": "code"},
    )

    result = await NPUSemanticSearch.get_code_collection_stats(engine)

    assert result["document_count"] == 2
    assert seen == [True]


def _searcher(seen: list):
    return SimpleNamespace(
        _initialized=True, _collection=SimpleNamespace(count=_noting(seen, 5)), collection_name="docs"
    )


@pytest.mark.asyncio
async def test_documentation_stats_count_off_the_loop(monkeypatch):
    from api import knowledge_search_aggregator, knowledge_search_documentation

    seen: list = []
    searcher = _searcher(seen)
    for module in (knowledge_search_documentation, knowledge_search_aggregator):
        monkeypatch.setattr(module, "get_documentation_searcher", lambda: searcher)
    monkeypatch.setattr(knowledge_search_aggregator, "get_or_create_knowledge_base", AsyncMock(return_value=None))

    await knowledge_search_documentation.documentation_stats()
    await knowledge_search_aggregator.stats(req=MagicMock())

    assert seen == [True, True]


@pytest.mark.asyncio
async def test_chat_knowledge_stats_count_off_the_loop():
    from services.knowledge.service import ChatKnowledgeService

    seen: list = []
    service = SimpleNamespace(
        rag_service=SimpleNamespace(get_stats=lambda: {}),
        intent_detector=None,
        context_enhancer=None,
        doc_searcher=_searcher(seen),
    )

    result = await ChatKnowledgeService.get_knowledge_stats(service)

    assert result["documentation_chunks"] == 5
    assert seen == [True]


@pytest.mark.asyncio
async def test_a_deleted_documents_chunks_are_removed_off_the_loop(monkeypatch):
    from services import documentation_watcher
    from services.knowledge import doc_indexer

    seen: list = []
    indexer = SimpleNamespace(
        initialize=AsyncMock(return_value=True), _collection=SimpleNamespace(delete=_noting(seen, None))
    )
    monkeypatch.setattr(doc_indexer, "get_doc_indexer_service", lambda: indexer)
    path = documentation_watcher.PROJECT_ROOT / "docs" / "gone.md"

    await documentation_watcher.DocumentationWatcherService._handle_deletion(SimpleNamespace(), path)

    assert seen == [True]


@pytest.mark.asyncio
async def test_the_documentation_searcher_is_opened_and_searched_off_the_loop(monkeypatch):
    from api import knowledge_search_aggregator, knowledge_search_documentation

    opened, used = [], []
    searcher = _searcher(used)
    searcher.search = _noting(used, [])
    for module in (knowledge_search_documentation, knowledge_search_aggregator):
        monkeypatch.setattr(module, "get_documentation_searcher", _noting(opened, searcher))
    monkeypatch.setattr(knowledge_search_aggregator, "get_or_create_knowledge_base", AsyncMock(return_value=None))

    await knowledge_search_documentation.search_documentation(query="deploy")
    await knowledge_search_documentation.documentation_stats()
    await knowledge_search_aggregator.stats(req=MagicMock())

    assert opened == [True, True, True]
    assert used == [True, True, True]


@pytest.mark.asyncio
async def test_the_seed_status_is_read_off_the_loop():
    from services.knowledge.cognition_seeder import CognitionSeeder

    seen: list = []
    rows = {"ids": ["a"], "metadatas": [{"seeded": "true", "relative_path": "docs/a.md"}]}
    collection = SimpleNamespace(get=_noting(seen, rows))
    seeder = CognitionSeeder.__new__(CognitionSeeder)
    seeder._initialized = True
    seeder._client = SimpleNamespace(
        list_collections=_noting(seen, [SimpleNamespace(name="docs")]), get_collection=_noting(seen, collection)
    )

    (status,) = await seeder.get_seed_status()

    assert (status.collection, status.document_count) == ("docs", 1)
    assert seen and all(seen), seen


@pytest.mark.asyncio
async def test_the_benchmark_store_is_opened_filled_and_dropped_off_the_loop(monkeypatch):
    import chromadb

    from api import knowledge_rag
    from knowledge import rag_benchmarks

    seen: list = []
    collection = SimpleNamespace(add=_noting(seen, None))
    client = SimpleNamespace(create_collection=_noting(seen, collection), delete_collection=_noting(seen, None))
    names = ("split_used", "dev_size", "test_size", "tuned_on_dev", "held_out_score", "mean_precision_at_k")
    report = SimpleNamespace(results=[], **dict.fromkeys(names, 0))
    monkeypatch.setattr(chromadb, "EphemeralClient", _noting(seen, client))
    monkeypatch.setattr(rag_benchmarks, "BenchmarkHarness", lambda **_kw: SimpleNamespace(run=lambda *_a: report))
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=None))

    await knowledge_rag.run_rag_benchmark(request=SimpleNamespace(split="all", k=5), admin_check=True)

    assert seen == [True, True, True, True]


@pytest.mark.asyncio
async def test_two_first_callers_set_milvus_up_once(monkeypatch):
    asked: list = []
    provider = _milvus(monkeypatch, lambda: asked.append(True) or True)

    await asyncio.gather(provider.initialize(), provider.initialize())

    assert len(asked) == 1


@pytest.mark.asyncio
async def test_the_host_scan_looks_for_changed_files_off_the_loop(monkeypatch):
    from api import knowledge_maintenance

    seen: list = []
    monkeypatch.setattr(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(knowledge_maintenance, "_perform_fast_scan", _noting(seen, (MagicMock(), {})))
    request = SimpleNamespace(machine_id="host", force=False, scan_type="manpages", auto_vectorize=False)

    await knowledge_maintenance.scan_host_changes(admin_check=True, req=MagicMock(), request_data=request)

    assert seen == [True]
