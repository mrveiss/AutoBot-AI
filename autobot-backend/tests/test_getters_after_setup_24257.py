# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared getters hand out an instance only once its setup has finished (#24257, #22597).

Each kind of move is driven through its real getter: a second caller during setup, a failed setup followed by
a good one, and a first caller that is cancelled. The places that keep a degraded object on purpose are pinned too.
"""

import asyncio
import importlib

import pytest


class _Setup:
    """A setup step that waits for the test to let it go, and can be told to fail."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.fail = False
        self.runs = 0

    async def __call__(self, *_args, **_kwargs):
        self.runs += 1
        self.started.set()
        await self.release.wait()
        if self.fail:
            raise ConnectionError("store down")
        return object()


async def _singleton_getter(monkeypatch, setup):
    """A singleton-factory getter over a class with its own ``initialize``."""
    from services import security_memory_integration as module

    async def _initialize(integration):
        integration.ready = await setup()

    monkeypatch.setattr(module.SecurityMemoryIntegration, "initialize", _initialize)
    module.get_security_memory_integration.set_for_test(None)
    return module.get_security_memory_integration, lambda integration: integration.ready


async def _store_getter(monkeypatch, setup):
    """A single awaited value behind ``SingleFlight``."""
    import utils.async_chromadb_client as chroma
    from memory.trajectory_store import TrajectoryStore

    class _Client:
        async def get_or_create_collection(self, **_kwargs):
            return await setup()

    async def _client():
        return _Client()

    monkeypatch.setattr(chroma, "get_async_chromadb_client", _client)
    store = TrajectoryStore()
    return store._get_collection, lambda collection: collection


GETTERS = [_singleton_getter, _store_getter]


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_second_caller_waits_for_the_finished_object(monkeypatch, build):
    setup = _Setup()
    getter, ready = await build(monkeypatch, setup)
    first = asyncio.create_task(getter())
    await setup.started.wait()
    second = asyncio.create_task(getter())
    await asyncio.sleep(0)
    assert not second.done(), "handed out before the setup finished"

    setup.release.set()
    a, b = await asyncio.gather(first, second)
    assert a is b and ready(a) is not None
    assert setup.runs == 1


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_failed_setup_leaves_nothing_and_the_next_call_tries_again(monkeypatch, build):
    setup = _Setup()
    setup.release.set()
    setup.fail = True
    getter, ready = await build(monkeypatch, setup)
    with pytest.raises((ConnectionError, RuntimeError)):
        await getter()

    setup.fail = False
    assert ready(await getter()) is not None
    assert setup.runs == 2


@pytest.mark.parametrize("build", GETTERS)
@pytest.mark.asyncio
async def test_a_cancelled_first_caller_does_not_cancel_the_setup(monkeypatch, build):
    setup = _Setup()
    getter, ready = await build(monkeypatch, setup)
    first = asyncio.create_task(getter())
    await setup.started.wait()
    second = asyncio.create_task(getter())
    await asyncio.sleep(0)

    first.cancel()
    await asyncio.wait((first,))
    setup.release.set()
    assert ready(await second) is not None
    assert setup.runs == 1


@pytest.mark.parametrize(
    "module_name,class_name,getter_name",
    [
        ("services.semantic_query_cache", "SemanticQueryCache", "get_semantic_query_cache"),
        ("services.topic_retrieval_cache", "TopicRetrievalCache", "get_topic_retrieval_cache"),
    ],
)
@pytest.mark.asyncio
async def test_a_cache_without_chroma_is_handed_out_degraded_and_not_retried(
    monkeypatch, module_name, class_name, getter_name
):
    """A stated exception to "nothing is kept": a miss is cheaper than a connect that fails per query."""
    module = importlib.import_module(module_name)
    attempts = []

    async def _no_collection(_self):
        attempts.append(1)

    monkeypatch.setattr(getattr(module, class_name), "_get_or_create_collection", _no_collection)
    getter = getattr(module, getter_name)
    getter.set_for_test(None)
    try:
        cache = await getter()
        assert await getter() is cache
        assert not cache.is_initialized
        assert len(attempts) == 1
    finally:
        getter.set_for_test(None)


@pytest.mark.asyncio
async def test_the_learning_engine_getter_builds_an_initialised_engine(monkeypatch):
    import autobot_shared.redis_client as redis_client
    from api import analytics_pattern_learning as module

    async def _no_redis(*_args, **_kwargs):
        return None

    monkeypatch.setattr(redis_client, "get_async_redis_client", _no_redis)
    module.get_learning_engine.set_for_test(None)
    try:
        engine = await module.get_learning_engine()
        assert engine.is_initialized
        assert await engine.initialize() is True
    finally:
        module.get_learning_engine.set_for_test(None)


@pytest.mark.asyncio
async def test_the_sync_service_is_built_when_only_the_rag_optimizer_fails(monkeypatch):
    from services import knowledge_sync_service as module

    class _Incremental:
        async def initialize(self):
            pass

        def get_sync_status(self):
            return {}

    async def _broken_optimizer():
        raise RuntimeError("RAG optimizer setup failed")

    monkeypatch.setattr(module, "IncrementalKnowledgeSync", _Incremental)
    monkeypatch.setattr(module, "get_rag_optimizer", _broken_optimizer)
    module.get_sync_service.set_for_test(None)
    try:
        service = await module.get_sync_service()
        assert service.rag_optimizer is None
        assert service.get_sync_status()["sync_history_count"] == 0
    finally:
        module.get_sync_service.set_for_test(None)


@pytest.mark.parametrize("make_broken", ["unreadable", "unwritable"])
@pytest.mark.asyncio
async def test_the_worker_manager_runs_with_an_empty_registry_without_its_config_file(
    monkeypatch, tmp_path, make_broken
):
    from services import npu_worker_manager as module

    blocker = tmp_path / "blocker"
    if make_broken == "unreadable":
        blocker.mkdir()  # exists, and cannot be opened as a file
        config_file = blocker
    else:
        await asyncio.to_thread(blocker.write_text, "", encoding="utf-8")  # a file where a directory belongs
        config_file = blocker / "npu_workers.yaml"
    monkeypatch.setattr(module, "NPU_WORKERS_CONFIG", config_file)
    module.get_worker_manager.set_for_test(None)
    manager = None
    try:
        manager = await module.get_worker_manager()
        assert manager._workers == {}
    finally:
        module.get_worker_manager.set_for_test(None)
        if manager is not None:
            manager._pulse_task.cancel()
            await manager.stop_health_monitoring()


@pytest.mark.asyncio
async def test_the_cache_manager_tries_redis_once(monkeypatch):
    """A repeat is not cheap while the circuit breaker is closed, and this is on every cache call."""
    from utils import advanced_cache_manager as module

    attempts = []

    async def _no_redis(*_args, **_kwargs):
        attempts.append(1)

    monkeypatch.setattr(module, "get_redis_client", lambda **_kwargs: None)
    monkeypatch.setattr(module, "get_async_redis_client", _no_redis)
    cache = module.AdvancedCacheManager()
    await cache._ensure_redis_client()
    await cache._ensure_redis_client()
    assert cache.redis_client is None
    assert len(attempts) == 1


@pytest.mark.asyncio
async def test_a_chunker_whose_model_failed_to_load_is_not_handed_out(monkeypatch):
    """The old getter stored the chunker before loading its model, so a failure stayed for good."""
    import utils.semantic_chunker as chunkers
    from api.codebase_analytics import npu_embeddings

    class _Chunker:
        loads = 0

        async def load_embedding_model(self):
            self.loads += 1
            if self.loads == 1:
                raise OSError("no model")

    chunker = _Chunker()
    monkeypatch.setattr(chunkers, "get_semantic_chunker", lambda: chunker)
    npu_embeddings._loaded_semantic_chunker.set_for_test(None)
    try:
        assert await npu_embeddings._get_semantic_chunker() is None
        assert await npu_embeddings._get_semantic_chunker() is chunker
        assert chunker.loads == 2
    finally:
        npu_embeddings._loaded_semantic_chunker.set_for_test(None)


@pytest.mark.asyncio
async def test_an_orchestrator_the_sync_accessor_built_is_initialised_before_it_is_handed_out(monkeypatch):
    import orchestrator

    class _Orchestrator:
        ready = False

        async def initialize(self):
            self.ready = True

    built = _Orchestrator()
    monkeypatch.setattr(orchestrator, "_orchestrator_instance", built)
    await orchestrator.get_orchestrator.reset()
    try:
        assert await orchestrator.get_orchestrator() is built
        assert built.ready
    finally:
        await orchestrator.get_orchestrator.reset()


@pytest.mark.asyncio
async def test_a_new_sqlite_pool_fills_without_deadlocking(tmp_path):
    """Filling held the pool lock while each new connection took it again."""
    from utils.async_database_pool import AsyncSQLiteConnectionPool

    pool = AsyncSQLiteConnectionPool(str(tmp_path / "pool.db"), pool_size=2)
    try:
        await asyncio.wait_for(asyncio.gather(pool._initialize_pool(), pool._initialize_pool()), timeout=10)
        assert pool._pool.qsize() == 2
    finally:
        await pool.close_all()
