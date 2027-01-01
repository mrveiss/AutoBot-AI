# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A documentation index that was never built finds nothing; one that cannot be opened is a failed search."""

import asyncio
from types import SimpleNamespace

import pytest

import knowledge.backends as backends
from autobot_shared.embedding_model import SearchFailedError
from knowledge.backends.memory_adapter import MemoryClient
from services.knowledge import doc_index_reopen, org_knowledge_config
from services.knowledge.doc_indexer import DocIndexerService
from services.knowledge.doc_searcher import DocumentationSearcher


def _store(monkeypatch, client) -> None:
    monkeypatch.setattr(backends, "get_default_client", lambda **_kwargs: client)


def _no_store(monkeypatch) -> None:
    def _refuse(**_kwargs):
        raise OSError("the store is locked")

    monkeypatch.setattr(backends, "get_default_client", _refuse)


class _UnreadableCollection(MemoryClient):
    def get_collection(self, name):
        raise ValueError(f"no such collection: {name}")  # what the ChromaDB adapter raises for any failure


def test_an_index_that_was_never_built_finds_nothing(monkeypatch):
    _store(monkeypatch, MemoryClient())

    assert DocumentationSearcher().search("how do I deploy") == []


def test_an_empty_index_finds_nothing(monkeypatch):
    client = MemoryClient()
    client.get_or_create_collection("autobot_docs")
    _store(monkeypatch, client)

    assert DocumentationSearcher().search("how do I deploy") == []


def test_a_store_that_cannot_be_opened_is_a_failed_search(monkeypatch):
    _no_store(monkeypatch)
    searcher = DocumentationSearcher()

    assert searcher.initialize() is False  # chat start-up goes on
    with pytest.raises(SearchFailedError):
        searcher.search("how do I deploy")


def test_a_built_index_that_cannot_be_opened_is_a_failed_search(monkeypatch):
    client = _UnreadableCollection()
    client.get_or_create_collection("autobot_docs")
    _store(monkeypatch, client)

    with pytest.raises(SearchFailedError):
        DocumentationSearcher().search("how do I deploy")


@pytest.mark.asyncio
async def test_the_documentation_search_route_does_not_answer_empty_for_a_broken_store(monkeypatch):
    from api import knowledge_search_documentation as route

    _no_store(monkeypatch)
    monkeypatch.setattr(route, "get_documentation_searcher", DocumentationSearcher)

    with pytest.raises(SearchFailedError):
        await route.search_documentation(query="how do I deploy")


@pytest.mark.asyncio
async def test_the_indexer_raises_after_a_failed_set_up_and_not_before_one(monkeypatch):
    _no_store(monkeypatch)
    indexer = DocIndexerService()

    assert await indexer.search("how do I deploy") == []  # nobody set it up: nothing indexed
    assert await indexer.initialize() is False
    with pytest.raises(SearchFailedError):
        await indexer.search("how do I deploy")
    await doc_index_reopen._reopening.drain(5)  # the retry that search started


class _Embedder:
    def __init__(self, **_kwargs) -> None:
        pass

    def get_text_embedding(self, _text):
        return [1.0, 0.0]


def _model_server_back(monkeypatch, client) -> list:
    """The store answers again; returns the list that counts the set-up attempts."""
    from llama_index.embeddings import ollama

    attempts: list = []

    async def _effective(_org_id):
        return SimpleNamespace(embedding_model="test-embedder", embedding_dimension=2)

    def _open(**_kwargs):
        attempts.append(1)
        return client

    monkeypatch.setattr(backends, "get_default_client", _open)
    monkeypatch.setattr(ollama, "OllamaEmbedding", _Embedder)
    monkeypatch.setattr(
        org_knowledge_config,
        "get_org_knowledge_config_service",
        lambda: SimpleNamespace(get_effective=_effective),
    )
    return attempts


def _built_index() -> MemoryClient:
    client = MemoryClient()
    client.get_or_create_collection("autobot_docs").upsert(
        ids=["a"], documents=["deploy guide"], embeddings=[[1.0, 0.0]], metadatas=[{"file_path": "docs/a.md"}]
    )
    return client


@pytest.fixture
def clock(monkeypatch) -> list:
    now = [1000.0]
    monkeypatch.setattr(doc_index_reopen, "monotonic", lambda: now[0])
    return now


async def _failed_indexer(monkeypatch) -> DocIndexerService:
    _no_store(monkeypatch)
    indexer = DocIndexerService()
    assert await indexer.initialize() is False
    return indexer


async def _refused_search(indexer) -> None:
    with pytest.raises(SearchFailedError):
        await indexer.search("how do I deploy")


@pytest.mark.asyncio
async def test_a_failed_set_up_heals_after_the_cooldown(monkeypatch, clock):
    indexer = await _failed_indexer(monkeypatch)
    await _refused_search(indexer)  # starts a retry, which fails too
    await doc_index_reopen._reopening.drain(5)
    attempts = _model_server_back(monkeypatch, _built_index())

    await _refused_search(indexer)  # within the cooldown: no retry
    await doc_index_reopen._reopening.drain(5)
    assert attempts == []

    clock[0] += doc_index_reopen.REOPEN_COOLDOWN_SECONDS
    await _refused_search(indexer)  # answers at once and starts the retry
    await doc_index_reopen._reopening.drain(5)

    assert [hit.source_path for hit in await indexer.search("how do I deploy")] == ["docs/a.md"]
    assert attempts == [1]


@pytest.mark.asyncio
async def test_two_searches_at_once_start_one_retry(monkeypatch, clock):
    indexer = await _failed_indexer(monkeypatch)
    attempts = _model_server_back(monkeypatch, _built_index())

    await asyncio.gather(_refused_search(indexer), _refused_search(indexer))
    await doc_index_reopen._reopening.drain(5)

    assert attempts == [1]


@pytest.mark.asyncio
async def test_a_retry_creates_no_collection(monkeypatch, clock):
    indexer = await _failed_indexer(monkeypatch)
    client = MemoryClient()
    _model_server_back(monkeypatch, client)

    await _refused_search(indexer)
    await doc_index_reopen._reopening.drain(5)

    assert client.list_collections() == []
    assert await indexer.search("how do I deploy") == []  # nothing was ever built: not a failure


@pytest.mark.asyncio
async def test_a_retry_deletes_nothing_on_a_dimension_mismatch(monkeypatch, clock):
    monkeypatch.setenv("AUTOBOT_KNOWLEDGE_AUTO_REINDEX_ON_DIM_MISMATCH", "true")
    indexer = await _failed_indexer(monkeypatch)
    client = MemoryClient()
    client.get_or_create_collection("autobot_docs").upsert(
        ids=["a"], documents=["old"], embeddings=[[1.0, 0.0, 0.0]], metadatas=[{"file_path": "docs/a.md"}]
    )
    _model_server_back(monkeypatch, client)

    await _refused_search(indexer)
    await doc_index_reopen._reopening.drain(5)

    assert client.get_collection("autobot_docs").count() == 1
    await _refused_search(indexer)
