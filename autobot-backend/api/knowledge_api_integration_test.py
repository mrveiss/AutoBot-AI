# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge API flows over the served routes (#161, #162).

The route functions are real; only the stores behind them are stand-ins: Redis,
the vector store and the knowledge base object.
"""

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
from knowledge.ownership import KnowledgeOwnership
from knowledge.search import SearchMixin
from knowledge.vector_search_engine import VectorSearchResult
from testkit.fake_redis_pipeline import FakeAsyncPipeline, FakePipeline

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
def kb(monkeypatch):
    stand_in = _KB()
    for module in (kn, knowledge_categories, knowledge_search, knowledge_vectorization):
        monkeypatch.setattr(module, "get_or_create_knowledge_base", AsyncMock(return_value=stand_in))

    async def held(kb_instance, fact_ids):
        return kb_instance.vectors.intersection(fact_ids)

    monkeypatch.setattr(knowledge_vectorization, "vectorized_ids", held)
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
    return TestClient(app)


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
