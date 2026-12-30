# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Context reindex opens an existing collection where it lives and surfaces failures (#23802).

The real client factory and its cache run; only the sync store under them is a fake, because
``conftest.py`` stubs ``chromadb``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from chromadb.errors import NotFoundError

import knowledge_factory
import utils.async_chromadb_client as async_mod
import utils.chromadb_client as sync_mod
from api import knowledge_vectorization as vectorization
from knowledge import own_store
from knowledge.pipeline.base import PipelineContext

_DOC_ID = "11111111-1111-1111-1111-111111111111"


def _matches(metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
    """The subset of the Chroma ``where`` grammar the reindex filters use."""
    if not where:
        return True
    if "$and" in where:
        return all(_matches(metadata, clause) for clause in where["$and"])
    for key, expected in where.items():
        if isinstance(expected, dict):
            if "$ne" in expected and metadata.get(key) == expected["$ne"]:
                return False
            if "$nin" in expected and metadata.get(key) in expected["$nin"]:
                return False
        elif metadata.get(key) != expected:
            return False
    return True


def _fake_embedding_function(texts: list[str]) -> list[list[float]]:
    """A stand-in for the KB's own embedding model (nomic-embed-text, 768 dims)."""
    return [[float(index)] * 768 for index in range(len(texts))]


class _Collection:
    def __init__(
        self,
        name: str,
        ids: list[str],
        metadatas: dict[str, dict[str, Any]] | None = None,
        embedding_function=None,
        embedding_dim: int | None = None,
    ):
        self.name = name
        self.ids = list(ids)
        self.metadatas = {cid: dict((metadatas or {}).get(cid, {})) for cid in self.ids}
        self.documents = {cid: f"chunk {cid}" for cid in self.ids}
        self.embedding_function = embedding_function
        self.embedding_dim = embedding_dim
        self.upserts: list[list[str]] = []
        self.upsert_embeddings: list[list[list[float]]] = []
        self.read_error: Exception | None = None

    def count(self) -> int:
        return len(self.ids)

    def get(
        self,
        ids: list[str] | None = None,
        where: dict[str, Any] | None = None,
        include: list[str] | None = None,
        limit: int | None = None,
        offset: int | None = None,
        **_,
    ) -> dict[str, Any]:
        if self.read_error is not None:
            raise self.read_error
        selected = [cid for cid in self.ids if ids is None or cid in ids]
        selected = [cid for cid in selected if _matches(self.metadatas[cid], where)]
        start = offset or 0
        selected = selected[start : start + limit if limit else None]
        result: dict[str, Any] = {"ids": selected}
        fields = set(include if include is not None else ["documents", "metadatas"])
        if "documents" in fields:
            result["documents"] = [self.documents[cid] for cid in selected]
        if "metadatas" in fields:
            result["metadatas"] = [dict(self.metadatas[cid]) for cid in selected]
        return result

    def upsert(self, ids, embeddings=None, documents=None, metadatas=None, **_):
        if embeddings is None:
            raise ValueError(
                f"upsert on collection '{self.name}' requires embeddings: "
                "a documents-only upsert would embed with the wrong model"
            )
        for vector in embeddings:
            if self.embedding_dim is not None and len(vector) != self.embedding_dim:
                raise ValueError(
                    f"upsert on collection '{self.name}' embedding has dim {len(vector)}, "
                    f"expected {self.embedding_dim}"
                )
        self.upserts.append(list(ids))
        self.upsert_embeddings.append(list(embeddings))
        for index, cid in enumerate(ids):
            if cid not in self.ids:
                self.ids.append(cid)
            if documents is not None and index < len(documents):
                self.documents[cid] = documents[index]
            if metadatas is not None and index < len(metadatas):
                self.metadatas[cid] = dict(metadatas[index])


class _Store:
    def __init__(self, collections: dict[str, _Collection]):
        self.collections = dict(collections)
        self.created: list[str] = []
        self.fail_get: dict[str, Exception] = {}

    def _fail(self, name: str) -> None:
        if name in self.fail_get:
            raise self.fail_get[name]

    def list_collections(self):
        return list(self.collections.values())

    def get_collection(self, name: str, embedding_function=None):
        self._fail(name)
        if name not in self.collections:
            raise NotFoundError(f"Collection {name} does not exist")
        return self.collections[name]

    def get_or_create_collection(self, name: str, metadata=None, embedding_function=None):
        self._fail(name)
        self.created.append(name)
        if name not in self.collections:
            self.collections[name] = _Collection(name, [])
        return self.collections[name]

    def create_collection(self, name: str, metadata=None, embedding_function=None):
        return self.get_or_create_collection(name, metadata=metadata, embedding_function=embedding_function)


class _Settings:
    def __init__(self, values: dict[str, Any]):
        self.values = values

    def get_nested(self, path: str, default: Any = None) -> Any:
        return self.values.get(path, default)


class _Running:
    chromadb_collection = "autobot_memory"

    def __init__(self, settings: _Settings):
        self._settings = settings

    @property
    def chromadb_path(self) -> str:
        return str(self._settings.values["memory.chromadb.path"])


class _Cognifier:
    """Enough of the cognifier for the reindex to run without an LLM or Redis."""

    def __init__(self, *_args, **_kwargs):
        pass

    async def process(self, context: PipelineContext) -> PipelineContext:
        for chunk in context.chunks:
            chunk.content = f"context: {chunk.content}"
            chunk.metadata["has_context"] = True
        return context


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """A default store and a separate own store holding the knowledge base's collection."""
    monkeypatch.chdir(tmp_path)
    own = tmp_path / "own"
    own.mkdir()
    (own / "chroma.sqlite3").touch()
    meta = {"document_id": _DOC_ID}
    own_main = _Collection(
        "autobot_memory",
        ["own-1", "own-2"],
        {"own-1": meta, "own-2": meta},
        embedding_function=_fake_embedding_function,
        embedding_dim=768,
    )
    default_main = _Collection("autobot_memory", ["default-1"], {"default-1": meta})
    knowledge = _Collection("knowledge_vectors", ["k-1"], {"k-1": meta})
    company = _Collection("company_a", ["c-1"], {"c-1": meta})
    opened = {
        "data/chromadb": _Store({"autobot_memory": default_main, "knowledge_vectors": knowledge, "company_a": company}),
        str(own): _Store({"autobot_memory": own_main}),
    }
    for module in (async_mod, sync_mod):
        monkeypatch.setattr(module, "_CHROMADB_HOST", "")
    monkeypatch.setattr(async_mod, "_async_client_cache", {})
    monkeypatch.setattr(sync_mod, "get_chromadb_client", lambda path, *_a, **_k: opened[path])
    monkeypatch.setattr(own_store, "own_collection_names", lambda: {"autobot_memory"})
    configured = {"memory.chromadb.path": str(own)}
    monkeypatch.setattr(own_store, "get_config_manager", lambda: _Settings(configured))
    monkeypatch.setattr(knowledge_factory, "peek_knowledge_base", lambda: _Running(_Settings(configured)))
    return SimpleNamespace(
        own=str(own),
        opened=opened,
        own_main=own_main,
        default_main=default_main,
        knowledge=knowledge,
        company=company,
    )


@pytest.fixture(autouse=True)
def cognifier(monkeypatch):
    monkeypatch.setattr(vectorization, "ContextGeneratorCognifier", _Cognifier)


async def _run(collection_name: str, batch_size: int = 10) -> dict[str, Any]:
    await vectorization._reindex_with_context_task(collection_name, batch_size)
    return dict(vectorization._reindex_state)


async def test_unknown_collection_fails_naming_it_and_creates_nothing(stores):
    state = await _run("never_made")

    assert state["error"] and "never_made" in state["error"]
    assert stores.opened["data/chromadb"].created == []
    assert stores.opened[stores.own].created == []
    assert "never_made" not in stores.opened["data/chromadb"].collections
    assert "never_made" not in stores.opened[stores.own].collections
    assert state["is_running"] is False


async def test_the_knowledge_base_collection_is_reindexed_in_its_own_store(stores):
    state = await _run("autobot_memory")

    assert state["error"] is None
    assert state["total_count"] == 2
    assert state["enriched_count"] == 2
    assert stores.own_main.upserts == [["own-1", "own-2"]]
    assert stores.default_main.upserts == []
    assert all(stores.own_main.metadatas[cid].get("has_context") is True for cid in ("own-1", "own-2"))
    # The enriched chunks are upserted with embeddings from the collection's
    # own model (768 dims), not documents-only with the default model.
    assert len(stores.own_main.upsert_embeddings) == 1
    assert stores.own_main.upsert_embeddings[0] == [[0.0] * 768, [1.0] * 768]
    assert stores.own_main.documents["own-1"] == "context: chunk own-1"
    assert stores.own_main.documents["own-2"] == "context: chunk own-2"


async def test_a_collection_without_an_embedding_function_fails_the_reindex_with_an_error(stores):
    state = await _run("knowledge_vectors")

    assert state["error"] and "knowledge_vectors" in state["error"]
    assert "embedding function" in state["error"]
    assert state["enriched_count"] == 0
    assert state["total_count"] == 1
    assert stores.knowledge.upserts == []
    assert stores.knowledge.upsert_embeddings == []
    assert state["is_running"] is False


async def test_a_collection_whose_ids_cannot_be_read_shows_the_error(stores):
    stores.knowledge.read_error = RuntimeError("chroma read failed")

    state = await _run("knowledge_vectors")

    assert state["error"] and "knowledge_vectors" in state["error"]
    assert "chroma read failed" in state["error"]
    assert state["is_running"] is False


async def test_an_unopenable_collection_shows_the_error(stores):
    stores.opened["data/chromadb"].fail_get["company_a"] = RuntimeError("store offline")

    state = await _run("company_a")

    assert state["error"] and "company_a" in state["error"]
    assert "store offline" in state["error"]
    assert state["is_running"] is False


def test_fake_collection_upsert_rejects_documents_only(stores):
    with pytest.raises(ValueError, match="requires embeddings"):
        stores.own_main.upsert(ids=["own-1"], documents=["chunk own-1"])


def test_fake_collection_upsert_rejects_wrong_dimension(stores):
    with pytest.raises(ValueError, match="expected 768"):
        stores.own_main.upsert(ids=["own-1"], embeddings=[[0.1, 0.2]])


async def test_a_failure_to_get_the_client_shows_the_error_naming_the_collection(stores, monkeypatch):
    async def _boom(*_args, **_kwargs):
        raise RuntimeError("client factory failed")

    monkeypatch.setattr(vectorization, "get_async_chromadb_client", _boom)

    state = await _run("autobot_memory")

    assert state["error"] and "autobot_memory" in state["error"]
    assert "client factory failed" in state["error"]
    assert state["is_running"] is False


def test_collection_embedding_function_prefers_the_raw_embedding_function(stores):
    stores.own_main.embedding_function = None
    stores.own_main._embedding_function = lambda texts: [[0.0] for _ in texts]

    embedding_function = vectorization._collection_embedding_function(stores.own_main)

    assert embedding_function(["a", "b"]) == [[0.0], [0.0]]
