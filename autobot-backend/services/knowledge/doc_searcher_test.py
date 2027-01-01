# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A documentation index that was never built finds nothing; one that cannot be opened is a failed search."""

import pytest

import knowledge.backends as backends
from autobot_shared.embedding_model import SearchFailedError
from knowledge.backends.memory_adapter import MemoryClient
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
