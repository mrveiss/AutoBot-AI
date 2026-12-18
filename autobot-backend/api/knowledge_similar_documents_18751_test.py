# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18751: GET /api/knowledge_base/documents/{id}/similar, through the real router and read filter."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_suggestions
from auth_middleware import get_current_user
from testkit.read_path_fakes_16665 import PRIVATE_A, PRIVATE_B, SHARED, FakeKB, _fact

ALICE, BOB = {"user_id": "alice"}, {"user_id": "bob"}


class _RecordingKB(FakeKB):
    def __init__(self):
        super().__init__()
        self.search_calls = []

    async def search(self, *args, **kwargs):
        self.search_calls.append(kwargs)
        return await super().search(*args, **kwargs)


def _get(user, path, kb=None):
    app = FastAPI()
    app.include_router(knowledge_suggestions.router, prefix="/api/knowledge_base")
    app.dependency_overrides[get_current_user] = lambda: user
    kb = kb or FakeKB()
    with (
        patch.object(knowledge_suggestions, "get_knowledge_base", AsyncMock(return_value=kb)),
        patch("services.audit_logger.audit_log", new=AsyncMock(return_value=True)),
    ):
        return TestClient(app).get(f"/api/knowledge_base/documents/{path}")


def test_similar_returns_readable_neighbours_without_the_document_itself():
    kb = _RecordingKB()
    response = _get(ALICE, "f-a/similar?limit=5", kb)

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert [r["content"] for r in body["results"]] == [SHARED]  # not f-a itself, not bob's private fact
    assert PRIVATE_B not in response.text
    assert kb.search_calls[0]["mode"] == "vector"


def test_similar_404_for_unknown_document():
    response = _get(ALICE, "does-not-exist/similar")

    assert response.status_code == 404


def test_similar_404_for_a_document_the_caller_cannot_read():
    unreadable = _get(BOB, "f-a/similar")
    absent = _get(BOB, "does-not-exist/similar")

    assert unreadable.status_code == 404
    assert unreadable.json() == absent.json()  # an existing private id is indistinguishable from an absent one


@pytest.mark.parametrize("limit", ["0", "9999"])
def test_similar_rejects_out_of_range_limit(limit):
    assert _get(ALICE, f"f-a/similar?limit={limit}").status_code == 422


class _RankedKB(FakeKB):
    """A vector search that returns the document's own chunks and unreadable facts first, honouring top_k."""

    def __init__(self):
        super().__init__()
        self.top_ks = []

    async def search(self, *args, **kwargs):
        self.top_ks.append(kwargs["top_k"])
        own = [_fact("f-a", PRIVATE_A, owner_id="alice", visibility="private") for _ in range(3)]
        hidden = [_fact("f-b", PRIVATE_B, owner_id="bob", visibility="private") for _ in range(2)]
        shared = [_fact(f"f-s{i}", SHARED, owner_id="admin", visibility="system") for i in range(3)]
        return (own + hidden + shared)[: kwargs["top_k"]]


def test_similar_overfetches_so_self_chunks_and_unreadable_hits_do_not_starve_the_result():
    kb = _RankedKB()
    response = _get(ALICE, "f-a/similar?limit=2", kb)

    assert response.status_code == 200
    assert [r["id"] for r in response.json()["results"]] == ["f-s0", "f-s1"]  # filtered, then cut to limit
    assert kb.top_ks == [2 * knowledge_suggestions._SIMILAR_OVERFETCH_FACTOR]


def test_similar_overfetch_is_capped():
    assert knowledge_suggestions._similar_fetch_size(10**6) == knowledge_suggestions._SIMILAR_MAX_FETCH
    assert knowledge_suggestions._similar_fetch_size(1) >= 2  # never below limit + 1


class _OutageKB(FakeKB):
    """get_fact answers None on a Redis error, exactly as the real one does, so an outage looks like absence."""

    def __init__(self, reachable: bool):
        super().__init__()
        self.redis_client = type("R", (), {"ping": staticmethod(lambda: _ping(reachable))})()

    def get_fact(self, fact_id):
        return None


def _ping(reachable: bool):
    if not reachable:
        raise ConnectionError("redis down")
    return True


def test_similar_503_when_a_missing_document_is_really_a_redis_outage():
    assert _get(ALICE, "f-a/similar", _OutageKB(reachable=False)).status_code == 503


def test_similar_404_when_the_store_is_up_and_the_document_is_absent():
    assert _get(ALICE, "f-a/similar", _OutageKB(reachable=True)).status_code == 404


class _ChunkedKB(FakeKB):
    """Ingestion's layout: chunk fact ids are "<doc>:chunk:<n>", every chunk carries metadata.document_id."""

    async def search(self, *args, **kwargs):
        chunks = [
            _fact(f"f-a:chunk:{i}", PRIVATE_A, owner_id="alice", visibility="private", document_id="f-a")
            for i in (1, 2)
        ]
        shared = [_fact("f-s", SHARED, owner_id="admin", visibility="system", document_id="f-s")]
        return chunks + shared


def test_similar_excludes_the_documents_own_chunks_by_metadata_document_id():
    response = _get(ALICE, "f-a/similar?limit=5", _ChunkedKB())

    assert response.status_code == 200
    assert [r["id"] for r in response.json()["results"]] == ["f-s"]  # no "f-a:chunk:N" leaks back


class _RecoveringKB(FakeKB):
    """The first read fails (get_fact answers None on a Redis error); the store is back before the ping."""

    def __init__(self):
        super().__init__()
        self.reads = 0
        self.redis_client = type("R", (), {"ping": staticmethod(lambda: True)})()

    def get_fact(self, fact_id):
        self.reads += 1
        return None if self.reads == 1 else super().get_fact(fact_id)


def test_similar_retries_the_read_once_after_a_successful_ping():
    kb = _RecoveringKB()
    response = _get(ALICE, "f-a/similar", kb)

    assert response.status_code == 200
    assert kb.reads == 2


def test_similar_retry_is_bounded_when_the_document_is_really_absent():
    kb = _RecoveringKB()
    kb.get_fact = lambda fact_id: setattr(kb, "reads", kb.reads + 1)  # always None
    response = _get(ALICE, "f-a/similar", kb)

    assert response.status_code == 404
    assert kb.reads == 2  # one read, one retry, no more


@pytest.mark.parametrize("raw", ["0", "-1"])
def test_similar_limits_env_is_clamped_and_default_never_exceeds_max(monkeypatch, raw):
    import importlib.util

    for name in ("MAX_LIMIT", "DEFAULT_LIMIT", "OVERFETCH_FACTOR", "MAX_FETCH"):
        monkeypatch.setenv(f"AUTOBOT_KB_SIMILAR_{name}", raw)
    spec = importlib.util.spec_from_file_location("_knowledge_suggestions_clamp_probe", knowledge_suggestions.__file__)
    probe = importlib.util.module_from_spec(spec)  # a private copy: the shared module keeps its import-time values
    spec.loader.exec_module(probe)

    assert (probe._SIMILAR_MAX_LIMIT, probe._SIMILAR_DEFAULT_LIMIT, probe._SIMILAR_OVERFETCH_FACTOR) == (1, 1, 1)
    assert probe._SIMILAR_MAX_FETCH == 2


@pytest.mark.parametrize("metadata", ["a string", ["x"], 7, None])
def test_non_dict_metadata_is_kept_and_does_not_crash_the_self_filter(metadata):
    hit = {"id": "f-other", "metadata": metadata}

    assert knowledge_suggestions._is_other_document(hit, "f-a") is True
    assert knowledge_suggestions._is_other_document({"id": "f-a", "metadata": metadata}, "f-a") is False
