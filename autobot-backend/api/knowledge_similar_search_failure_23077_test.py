# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23077: a similar-documents search that could not run is a 503, never ``success`` with ``[]``."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_suggestions
from auth_middleware import get_current_user
from autobot_shared.embedding_model import EmbeddingUnavailableError, SearchFailedError
from initialization.search_handlers import register_search_handlers
from knowledge import vector_search_engine as vse
from knowledge.search import SearchMixin
from services.claim_classifier import ClaimClassifier
from testkit.read_path_fakes_16665 import FakeKB

_ENGINE = "knowledge.search_components.basic_vector_search.get_vector_search_engine"
_INTERNAL = "chroma internal detail"


class _RealSearchKB(SearchMixin, FakeKB):
    """The real ``KB.search`` over fake facts; only the ChromaDB query under it is scripted."""

    def __init__(self, chroma):
        super().__init__()
        self.chroma = chroma

    def ensure_initialized(self) -> None:
        """No-op: irrelevant to this path."""

    async def _execute_vector_search(self, query, similarity_top_k, filters=None):
        return await self.chroma()


def _get_similar(engine_search, chroma):
    app = FastAPI()
    register_search_handlers(app)
    app.include_router(knowledge_suggestions.router, prefix="/api/knowledge_base")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "alice"}
    with (
        patch.object(knowledge_suggestions, "get_knowledge_base", AsyncMock(return_value=_RealSearchKB(chroma))),
        patch(_ENGINE, AsyncMock(return_value=SimpleNamespace(search=engine_search))),
        patch("services.audit_logger.audit_log", new=AsyncMock(return_value=True)),
    ):
        return TestClient(app, raise_server_exceptions=False).get("/api/knowledge_base/documents/f-a/similar")


@pytest.mark.parametrize("engine_error", [RuntimeError(_INTERNAL), SearchFailedError(_INTERNAL)])
def test_engine_and_chromadb_failing_answers_503_with_a_fixed_text(engine_error):
    response = _get_similar(AsyncMock(side_effect=engine_error), AsyncMock(side_effect=RuntimeError(_INTERNAL)))

    assert response.status_code == 503
    assert response.json() == {"detail": "Knowledge search failed"}
    assert _INTERNAL not in response.text


@pytest.mark.parametrize("engine_search", [AsyncMock(return_value=[]), AsyncMock(side_effect=RuntimeError("down"))])
def test_a_search_that_ran_and_found_nothing_stays_a_success(engine_search):
    response = _get_similar(engine_search, AsyncMock(return_value=[]))

    assert response.status_code == 200
    assert response.json() == {"success": True, "results": []}


def _gpu_engine(hybrid):
    """The real engine forced onto its GPU leg, with a CPU leg that answers one hit."""
    engine = vse.VectorSearchEngine()
    engine._gpu._hybrid = hybrid
    engine._cpu = SimpleNamespace(search=AsyncMock(return_value=[vse.VectorSearchResult(text="cpu", score=0.5)]))
    return engine


def _hybrid(index_type="hnsw", chromadb=True):
    answer = ([], SimpleNamespace(index_type=index_type))
    return SimpleNamespace(chromadb=object() if chromadb else None, search=AsyncMock(return_value=answer))


@pytest.mark.asyncio
@pytest.mark.parametrize("hybrid", [_hybrid(index_type="error"), _hybrid(chromadb=False)])
async def test_a_gpu_leg_that_could_not_search_falls_back_instead_of_finding_nothing(hybrid):
    engine = _gpu_engine(hybrid)

    with patch("knowledge.index_embedding_space.embed_in_index_space", AsyncMock(return_value=[0.0])):
        results = await engine.search("q", hardware_backend="gpu")

    assert [r.text for r in results] == ["cpu"]


def test_a_gpu_leg_without_a_store_and_a_failing_cpu_leg_answer_503():
    engine = _gpu_engine(_hybrid(chromadb=False))
    engine._cpu.search.side_effect = RuntimeError(_INTERNAL)

    async def search_on_gpu(**asked):
        return await engine.search(**{**asked, "hardware_backend": "gpu"})

    with patch("knowledge.index_embedding_space.embed_in_index_space", AsyncMock(return_value=[0.0])):
        response = _get_similar(search_on_gpu, AsyncMock(side_effect=RuntimeError(_INTERNAL)))

    assert response.status_code == 503
    engine._cpu.search.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_refused_embedding_space_does_not_build_the_shared_index():
    build = AsyncMock()
    refused = AsyncMock(side_effect=EmbeddingUnavailableError("not recorded"))

    with (
        patch("knowledge.index_embedding_space.embed_in_index_space", refused),
        patch("utils.gpu_vector_search.get_hybrid_vector_search", build),
        pytest.raises(EmbeddingUnavailableError),
    ):
        await vse._GPUBackend().search("q", 5, None)

    build.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_shared_index_built_without_a_client_takes_the_first_one_given(monkeypatch):
    from utils import gpu_vector_search as gpu

    await gpu._shared_hybrid_search.reset()
    monkeypatch.setattr(gpu.HybridVectorSearch, "initialize", AsyncMock(return_value=True))
    first, second = object(), object()

    try:
        built = await gpu.get_hybrid_vector_search()
        assert built.chromadb is None
        assert await gpu.get_hybrid_vector_search(chromadb_client=first) is built
        await gpu.get_hybrid_vector_search(chromadb_client=second)

        assert built.chromadb is first
    finally:
        await gpu._shared_hybrid_search.reset()


@pytest.mark.asyncio
async def test_a_gpu_leg_that_searched_and_found_nothing_is_not_retried():
    engine = _gpu_engine(_hybrid())

    with patch("knowledge.index_embedding_space.embed_in_index_space", AsyncMock(return_value=[0.0])):
        assert await engine.search("q", hardware_backend="gpu") == []

    engine._cpu.search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kb, failed",
    [
        ({"search": AsyncMock(return_value=[])}, False),
        ({"search": AsyncMock(side_effect=SearchFailedError("x"))}, True),
        ({"search": AsyncMock(return_value=None)}, True),
        ({}, True),
    ],
)
async def test_a_claim_whose_search_failed_is_marked_and_not_cached(monkeypatch, kb, failed):
    monkeypatch.setattr("services.claim_classifier.trusted_acl_epoch", AsyncMock(return_value="e1"))
    classifier = ClaimClassifier(SimpleNamespace(**kb))
    classifier._initialized = True
    classifier._redis_client = SimpleNamespace(get=AsyncMock(return_value=None), setex=AsyncMock())

    claim = await classifier.classify("the service runs")

    assert claim.metadata["kb_search_failed"] is failed
    assert classifier._redis_client.setex.await_count == (0 if failed else 1)
