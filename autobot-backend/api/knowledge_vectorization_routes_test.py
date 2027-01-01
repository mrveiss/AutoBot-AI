# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Refusals and failure paths of the vectorization routes (#162, #24445).

The routes are real; Redis and the knowledge base are stand-ins. The successful flows
are in ``knowledge_api_integration_test.py``.
"""

import asyncio
import json
from fnmatch import fnmatchcase
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_vectorization as mod
from auth_middleware import check_admin_permission, get_current_user
from testkit.fake_redis_pipeline import FakePipeline

ADMIN = {"user_id": "root", "role": "admin"}
USER = {"user_id": "alice", "role": "user"}


class _Store:
    """An in-memory Redis holding fact hashes and job strings."""

    def __init__(self):
        self.hashes = {"fact:t1": {"content": "text", "metadata": "{}"}}
        self.strings: dict = {}

    def get(self, key):
        return self.strings.get(key)

    def setex(self, key, _ttl, value):
        self.strings[key] = value

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def exists(self, key):
        return int(key in self.hashes or key in self.strings)

    def delete(self, *keys):
        return sum(self.strings.pop(key, None) is not None for key in keys)

    def scan(self, _cursor=0, match="*", count=None):
        return 0, [key for key in self.strings if fnmatchcase(key, match)]

    def pipeline(self):
        return FakePipeline(self)


def _put_job(kb, job_id: str, **data) -> None:
    kb.redis_client.strings[f"vectorization_job:{job_id}"] = json.dumps({"job_id": job_id, **data})


@pytest.fixture
def kb(monkeypatch):
    stand_in = SimpleNamespace(
        redis_client=_Store(),
        ownership_manager=None,
        vector_store=object(),
        vectorize_existing_fact=AsyncMock(return_value={"status": "success", "vector_indexed": True}),
        _scan_redis_keys_async=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(mod, "get_or_create_knowledge_base", AsyncMock(return_value=stand_in))
    monkeypatch.setattr(mod, "vectorized_ids", AsyncMock(return_value={"t1"}))
    return stand_in


@pytest.fixture
def client(kb):
    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    return TestClient(app)


def test_status_of_no_facts_asks_no_store(client):
    body = client.post("/vectorization_status", json={"fact_ids": []}).json()

    assert (body["statuses"], body["message"]) == ({}, "No fact IDs provided")
    mod.vectorized_ids.assert_not_awaited()


def test_a_repeated_status_request_is_answered_from_the_cache(client):
    first = client.post("/vectorization_status", json={"fact_ids": ["t1", "t2"]}).json()
    again = client.post("/vectorization_status", json={"fact_ids": ["t2", "t1"]}).json()

    assert (first["cached"], again["cached"]) == (False, True)
    assert again["summary"] == first["summary"]
    assert mod.vectorized_ids.await_count == 1


def test_a_status_request_for_too_many_facts_is_a_bad_request(client):
    response = client.post("/vectorization_status", json={"fact_ids": [f"f{n}" for n in range(1001)]})

    assert response.status_code == 400
    assert response.json()["detail"] == "Too many fact IDs. Maximum 1000 per request."
    mod.vectorized_ids.assert_not_awaited()


@pytest.mark.parametrize("fact_ids", [5, "t1", None, {"t1": 1}, ["t1", 2]])
def test_fact_ids_that_are_not_a_list_of_strings_are_a_bad_request(client, fact_ids):
    response = client.post("/vectorization_status", json={"fact_ids": fact_ids})

    assert response.status_code == 400
    assert response.json()["detail"] == "fact_ids must be a list of strings."
    mod.vectorized_ids.assert_not_awaited()


def test_a_failed_reindex_reports_no_exception_text(client, monkeypatch):
    monkeypatch.setattr(mod, "_reindex_state", dict(mod._reindex_state))
    monkeypatch.setattr(mod, "_run_reindex", AsyncMock(side_effect=RuntimeError("internal detail")))

    asyncio.run(mod._reindex_with_context_task("docs", 1))

    assert client.get("/reindex_with_context/status").json()["error"] == "Reindexing failed"


def test_an_unknown_fact_starts_no_job(client, kb):
    assert client.post("/vectorize_fact/nope").status_code == 404
    assert kb.redis_client.strings == {}


@pytest.mark.parametrize("force, calls", [(False, 0), (True, 1)])
def test_an_already_vectorized_fact_is_redone_only_when_forced(client, kb, force, calls):
    kb.redis_client.strings["llama_index/vector_t1"] = "stored"

    job_id = client.post("/vectorize_fact/t1", params={"force": force}).json()["job_id"]

    assert client.get(f"/vectorize_job/{job_id}").json()["job"]["status"] == "completed"
    assert kb.vectorize_existing_fact.await_count == calls


@pytest.mark.parametrize("user, job_id", [(ADMIN, "missing"), (USER, "j1")])
def test_a_job_that_is_unknown_or_not_the_callers_reads_as_absent(client, kb, user, job_id):
    _put_job(kb, "j1", fact_id="t1", status="failed")
    client.app.dependency_overrides[get_current_user] = lambda: user

    assert client.get(f"/vectorize_job/{job_id}").status_code == 404


def test_failed_jobs_of_facts_the_caller_may_not_read_are_left_out(client, kb):
    _put_job(kb, "j1", fact_id="t1", status="failed")
    client.app.dependency_overrides[get_current_user] = lambda: USER

    body = client.get("/vectorize_jobs/failed").json()

    assert (body["failed_jobs"], body["total_failed"]) == ([], 0)


@pytest.mark.parametrize("job_id, status", [("missing", 404), ("no-fact", 400)])
def test_a_job_that_cannot_be_retried_is_refused(client, kb, job_id, status):
    _put_job(kb, "no-fact", status="failed")

    assert client.post(f"/vectorize_jobs/{job_id}/retry").status_code == status
    kb.vectorize_existing_fact.assert_not_awaited()


def test_deleting_a_job_removes_it_once(client, kb):
    _put_job(kb, "j1", fact_id="t1", status="completed")

    assert client.delete("/vectorize_jobs/j1").status_code == 200
    assert kb.redis_client.strings == {}
    assert client.delete("/vectorize_jobs/j1").status_code == 404


def test_clearing_removes_the_failed_jobs_only(client, kb):
    _put_job(kb, "bad", fact_id="t1", status="failed")
    _put_job(kb, "good", fact_id="t1", status="completed")

    assert client.delete("/vectorize_jobs/failed/clear").json()["deleted_count"] == 1
    assert list(kb.redis_client.strings) == ["vectorization_job:good"]


def test_each_document_reports_its_own_result_without_exception_text(client, kb):
    async def vectorize(fact_id):
        if fact_id == "boom":
            raise RuntimeError("internal detail")
        if fact_id == "unindexed":
            return {"status": "success", "vector_indexed": False, "message": "No vector"}
        return {"status": "success", "vector_indexed": True}

    kb.vectorize_existing_fact = vectorize

    body = client.post("/vectorize_documents", json={"document_ids": ["ok", "unindexed", "boom"]}).json()

    assert (body["total"], body["succeeded"]) == (3, 1)
    assert [(r["status"], r.get("error")) for r in body["results"]] == [
        ("success", None),
        ("error", "No vector"),
        ("error", "Vectorization failed"),
    ]


def test_a_batch_run_without_facts_says_so(client, kb):
    body = client.post("/vectorize_facts").json()

    assert (body["processed"], body["message"]) == (0, "No facts found to vectorize")
    kb.vectorize_existing_fact.assert_not_awaited()


@pytest.mark.parametrize(
    "method, url",
    [
        ("post", "/vectorization_status"),
        ("post", "/vectorize_facts"),
        ("post", "/vectorize_fact/t1"),
        ("get", "/vectorize_job/j1"),
        ("get", "/vectorize_jobs/failed"),
        ("post", "/vectorize_jobs/j1/retry"),
        ("delete", "/vectorize_jobs/j1"),
        ("delete", "/vectorize_jobs/failed/clear"),
    ],
)
def test_without_a_knowledge_base_a_route_fails(client, monkeypatch, method, url):
    monkeypatch.setattr(mod, "get_or_create_knowledge_base", AsyncMock(return_value=None))
    body = {"json": {"fact_ids": ["t1"]}} if url == "/vectorization_status" else {}

    assert getattr(client, method)(url, **body).status_code == 500
