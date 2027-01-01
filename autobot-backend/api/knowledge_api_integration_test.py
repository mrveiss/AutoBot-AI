# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge API flows over the served routes (#161, #162).

The route functions are real; only the stores behind them are stand-ins: Redis,
the vector store and the knowledge base object.
"""

import asyncio
import json
from fnmatch import fnmatchcase
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.knowledge as kn
from api import knowledge_categories, knowledge_search, knowledge_vectorization
from auth_middleware import check_admin_permission, get_current_user
from knowledge import retrieval_invalidation, vector_membership
from knowledge.ownership import KnowledgeOwnership
from knowledge.search import SearchMixin
from knowledge.vector_search_engine import VectorSearchResult
from knowledge.write_buffer import VectorWriteBuffer, make_chromadb_flush_fn
from testkit.fake_redis_pipeline import FakeAsyncPipeline, FakePipeline
from testkit.progress_store import use_fake_progress_store

BASE = "/api/knowledge_base"
ADMIN = {"user_id": "root", "role": "admin"}
USER = {"user_id": "alice", "role": "user"}
CATEGORY_OF = {"t1": "tools", "t2": "tools", "s1": "security"}


class _Store:
    """An in-memory Redis: fact hashes, category index sets and job strings."""

    def __init__(self):
        self.hashes = {
            f"fact:{fact_id}": {"content": f"text of {fact_id}", "metadata": json.dumps({"category": category})}
            for fact_id, category in CATEGORY_OF.items()
        }
        self.sets = {"category:index:tools": {"t1", "t2"}, "category:index:security": {"s1"}}
        self.strings: dict = {}

    def get(self, key):
        return self.strings.get(key)

    def setex(self, key, _ttl, value):
        self.strings[key] = value

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def hstrlen(self, key, field):
        return len(self.hashes.get(key, {}).get(field, ""))

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def exists(self, key):
        return int(key in self.hashes or key in self.strings)

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def scan(self, _cursor=0, match="*", count=None):
        return 0, [key for key in [*self.hashes, *self.strings] if fnmatchcase(key, match)]

    def pipeline(self):
        return FakePipeline(self)


class _AsyncStore:
    """The async client over the same data, as ``KnowledgeBase.redis()`` returns."""

    def __init__(self, store: _Store):
        self.store = store

    def pipeline(self, transaction: bool = True):
        return FakeAsyncPipeline(self.store, transaction=transaction)

    async def scan_iter(self, match="*", count=None):
        for key in self.store.scan(match=match)[1]:
            yield key


class _VectorEngine:
    """The vector store's query: one hit per fact, narrowed by a ``category`` clause."""

    async def search(self, query, top_k, filters=None, hardware_backend="auto"):
        clauses = (filters or {}).get("$and", [filters or {}])
        wanted = {clause["category"] for clause in clauses if "category" in clause}
        return [
            VectorSearchResult(
                text=f"text of {fact_id}",
                score=0.9,
                metadata={"category": category, "owner_id": "root", "visibility": "system"},
                source=fact_id,
            )
            for fact_id, category in CATEGORY_OF.items()
            if not wanted or category in wanted
        ]


class _KB(SearchMixin):
    """The real ``KnowledgeBase.search`` over stand-in stores."""

    def __init__(self):
        super().__init__()
        self.redis_client = _Store()
        self.ownership_manager = KnowledgeOwnership(None)
        self.vector_store = object()
        self.vectors: set = set()
        self.unembeddable: set = set()

    def redis(self):
        return _AsyncStore(self.redis_client)

    def redis_ready(self):
        return True

    def ensure_initialized(self):
        """No-op: the stand-in store is always ready."""

    async def get_stats(self):
        return {"total_facts": len(CATEGORY_OF), "categories": ["tools", "security", "unused"]}

    async def get_category(self, category_id):
        return {"success": False, "message": f"Category not found: {category_id}"}

    async def record_fact_access(self, fact_ids):
        return None

    async def _scan_redis_keys_async(self, pattern):
        return self.redis_client.scan(match=pattern)[1]

    async def vectorize_existing_fact(self, fact_id):
        if fact_id in self.unembeddable:
            return {"status": "error", "message": "Fact could not be vectorized"}
        self.vectors.add(fact_id)
        return {"status": "success", "vector_indexed": True, "fact_id": fact_id}


@pytest.fixture
def tracker(monkeypatch):
    return use_fake_progress_store(monkeypatch)


@pytest.fixture
def kb(monkeypatch, tracker):
    stand_in = _KB()
    for module in (kn, knowledge_categories, knowledge_search, knowledge_vectorization):
        monkeypatch.setattr(module, "get_or_create_knowledge_base", AsyncMock(return_value=stand_in))

    async def held(kb_instance, fact_ids):
        return kb_instance.vectors.intersection(fact_ids)

    for module in (knowledge_vectorization, vector_membership):
        monkeypatch.setattr(module, "vectorized_ids", held)
    monkeypatch.setattr(
        "knowledge.search_components.basic_vector_search.get_vector_search_engine",
        AsyncMock(return_value=_VectorEngine()),
    )
    no_docs = SimpleNamespace(initialize=AsyncMock(return_value=False))
    monkeypatch.setattr("services.knowledge.doc_indexer.get_doc_indexer_service", lambda: no_docs)
    return stand_in


@pytest.fixture
def client(kb):
    app = FastAPI()
    for module in (kn, knowledge_search, knowledge_categories):
        app.include_router(module.router, prefix=BASE)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    with TestClient(app) as test_client:  # one event loop for every request, as one server has
        yield test_client


def _keys(response) -> dict:
    assert response.status_code == 200
    return {name: [f["key"] for f in facts] for name, facts in response.json()["categories"].items()}


def test_categories_are_listed_with_their_fact_counts(client):
    body = client.get(f"{BASE}/categories").json()

    assert {c["name"]: c["count"] for c in body["categories"]} == {"tools": 2, "security": 1, "unused": 0}
    assert (body["total"], body["degraded"]) == (3, False)


def test_a_category_filter_returns_only_that_categorys_facts(client):
    response = client.get(f"{BASE}/facts/by_category", params={"category": "tools"})

    assert _keys(response) == {"tools": ["fact:t1", "fact:t2"]}


def test_a_category_without_facts_answers_empty(client):
    response = client.get(f"{BASE}/facts/by_category", params={"category": "empty_category"})

    assert _keys(response) == {}
    assert response.json()["total_facts"] == 0


@pytest.mark.parametrize("category, found", [("tools", ["t1", "t2"]), (None, ["t1", "t2", "s1"])])
def test_search_is_narrowed_to_the_category_or_spans_all(client, category, found):
    client.app.dependency_overrides[get_current_user] = lambda: USER

    response = client.post(f"{BASE}/search", json={"query": "scanner", "mode": "semantic", "category": category})

    assert response.status_code == 200
    assert [hit["doc_id"] for hit in response.json()["results"]] == found


@pytest.mark.parametrize("category_id, status", [("missing-id", 404), ("invalid🔧category", 400)])
def test_an_unknown_or_malformed_category_id_is_refused(client, category_id, status):
    assert client.get(f"{BASE}/categories/{category_id}").status_code == status


def test_a_batch_run_accounts_for_every_fact(client, kb):
    kb.redis_client.strings["llama_index/vector_t1"] = "stored"
    kb.unembeddable.add("s1")

    response = client.post(f"{BASE}/vectorize_facts", params={"batch_size": 50, "batch_delay": 0})

    body = response.json()
    assert response.status_code == 200
    assert (body["processed"], body["success"], body["failed"], body["skipped"]) == (3, 1, 1, 1)
    assert kb.vectors == {"t2"}


def _status(client, fact_id: str) -> bool:
    response = client.post(f"{BASE}/vectorization_status", json={"fact_ids": [fact_id], "use_cache": False})
    assert response.status_code == 200
    return response.json()["statuses"][fact_id]["vectorized"]


def _job(client, job_id: str) -> dict:
    response = client.get(f"{BASE}/vectorize_job/{job_id}")
    assert response.status_code == 200
    return response.json()["job"]


def test_vectorizing_one_fact_changes_its_status(client):
    assert _status(client, "t1") is False

    started = client.post(f"{BASE}/vectorize_fact/t1")

    assert started.status_code == 200
    assert _job(client, started.json()["job_id"])["status"] == "completed"
    assert _status(client, "t1") is True


def _failed_jobs(client) -> list:
    response = client.get(f"{BASE}/vectorize_jobs/failed")
    assert response.status_code == 200
    return response.json()["failed_jobs"]


def _retry(client, job_id: str) -> dict:
    response = client.post(f"{BASE}/vectorize_jobs/{job_id}/retry")
    assert response.status_code == 200
    return _job(client, response.json()["new_job_id"])


def test_a_retried_job_succeeds_or_fails_on_its_own(client, kb):
    kb.unembeddable.update({"t1", "t2"})
    jobs = {f: client.post(f"{BASE}/vectorize_fact/{f}").json()["job_id"] for f in ("t1", "t2")}
    assert sorted(job["fact_id"] for job in _failed_jobs(client)) == ["t1", "t2"]

    kb.unembeddable.discard("t1")
    retried = {f: _retry(client, job_id) for f, job_id in jobs.items()}

    assert (retried["t1"]["status"], retried["t1"]["fact_id"]) == ("completed", "t1")
    assert (retried["t2"]["status"], retried["t2"]["error"]) == ("failed", "Fact could not be vectorized")
    assert kb.vectors == {"t1"}


def test_a_job_is_followed_from_enqueue_to_completion_on_the_tracker(client, kb, tracker):
    seen = []
    vectorize = kb.vectorize_existing_fact

    async def watched(fact_id):
        seen.extend(await tracker.list_progress("knowledge_vectorization"))
        return await vectorize(fact_id)

    kb.vectorize_existing_fact = watched
    job_id = client.post(f"{BASE}/vectorize_fact/t1").json()["job_id"]

    assert [(s["operation_id"], s["status"], s["progress"]["progress_percent"]) for s in seen] == [
        (job_id, "processing", 50)
    ]
    job = _job(client, job_id)
    assert (job["status"], job["progress"], job["fact_id"]) == ("completed", 100, "t1")
    assert "vectorization_job" not in "".join(kb.redis_client.strings)


def _cached_status(client, fact_id: str) -> bool:
    response = client.post(f"{BASE}/vectorization_status", json={"fact_ids": [fact_id], "use_cache": True})
    assert response.status_code == 200
    return response.json()["statuses"][fact_id]["vectorized"]


def _buffer_writes(kb) -> None:
    """Vectorize through the real write buffer and flush function; a vector is searchable once flushed."""
    store = SimpleNamespace(add=lambda nodes: kb.vectors.update(node.node_id for node in nodes))
    buffer = VectorWriteBuffer(make_chromadb_flush_fn(store))

    async def buffered(fact_id):
        await buffer.write(fact_id, [0.1], "text")
        return {"status": "success", "vector_indexed": True, "fact_id": fact_id}

    kb._write_buffer, kb.vectorize_existing_fact = buffer, buffered


def test_a_cached_status_does_not_outlive_the_vectorization(client, kb):
    _buffer_writes(kb)
    assert _cached_status(client, "t1") is False

    client.post(f"{BASE}/vectorize_fact/t1")

    assert _cached_status(client, "t1") is True


def test_a_batch_replaces_the_epoch_once_not_once_per_fact(client, kb, monkeypatch):
    _buffer_writes(kb)
    bump = AsyncMock()
    monkeypatch.setattr(retrieval_invalidation, "bump_acl_epoch_async", bump)

    response = client.post(f"{BASE}/vectorize_documents", json={"document_ids": ["t1", "t2"]})

    assert response.json()["succeeded"] == 2
    assert kb.vectors == {"t1", "t2"}
    assert bump.await_count == 1


@pytest.mark.parametrize("in_store, flagged", [(False, True), (True, False)], ids=["flag-only", "store-only"])
def test_the_vector_store_decides_whether_a_job_has_anything_to_do(client, kb, in_store, flagged):
    if in_store:
        kb.vectors.add("t1")
    if flagged:
        kb.redis_client.strings["llama_index/vector_t1"] = "stored"

    job_id = client.post(f"{BASE}/vectorize_fact/t1").json()["job_id"]

    assert (_job(client, job_id)["result"].get("status") == "skipped") is in_store
    assert _status(client, "t1") is True


def test_a_retry_keeps_its_link_and_takes_the_failed_jobs_off_the_list(client, kb):
    kb.unembeddable.add("t1")
    first = client.post(f"{BASE}/vectorize_fact/t1").json()["job_id"]
    second = _retry(client, first)
    assert (second["status"], second["retry_of"]) == ("failed", first)

    kb.unembeddable.discard("t1")
    third = _retry(client, second["job_id"])

    assert (third["status"], third["retry_of"]) == ("completed", second["job_id"])
    assert _failed_jobs(client) == []
    assert _job(client, first)["retried_by"] == third["job_id"]


def test_another_operation_is_not_a_vectorization_job(client, tracker):
    asyncio.run(tracker.update_progress("other", 5, operation_type="codebase_indexing", ttl_seconds=60))

    assert client.get(f"{BASE}/vectorize_job/other").status_code == 404
    assert client.delete(f"{BASE}/vectorize_jobs/other").status_code == 404


def test_a_job_that_cannot_be_recorded_is_not_started(client, kb, tracker, monkeypatch):
    monkeypatch.setattr(tracker, "update_progress", AsyncMock(return_value=False))

    assert client.post(f"{BASE}/vectorize_fact/t1").status_code == 500
    assert kb.vectors == set()


def _vector_store_down(monkeypatch) -> None:
    for module in (knowledge_vectorization, vector_membership):
        monkeypatch.setattr(module, "vectorized_ids", AsyncMock(return_value=None))


def test_with_the_vector_store_down_the_status_is_unknown(client, monkeypatch):
    _vector_store_down(monkeypatch)

    response = client.post(f"{BASE}/vectorization_status", json={"fact_ids": ["t1"]})

    assert response.status_code == 503


def test_with_the_vector_store_down_a_job_fails_and_embeds_nothing(client, kb, monkeypatch):
    _vector_store_down(monkeypatch)

    job = _job(client, client.post(f"{BASE}/vectorize_fact/t1").json()["job_id"])

    assert (job["status"], job["error"]) == ("failed", vector_membership.VECTOR_STORE_UNREACHABLE)
    assert kb.vectors == set()


def test_with_the_vector_store_down_a_batch_run_embeds_nothing(client, kb, monkeypatch):
    _vector_store_down(monkeypatch)

    response = client.post(f"{BASE}/vectorize_facts")

    assert response.status_code == 503
    assert kb.vectors == set()


def test_a_batch_run_skips_what_the_vector_store_holds(client, kb):
    kb.vectors.add("t1")

    body = client.post(f"{BASE}/vectorize_facts").json()

    assert (body["processed"], body["success"], body["skipped"]) == (3, 2, 1)
