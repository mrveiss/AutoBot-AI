# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A knowledge base that is not initialised, or could not be read, never answers as an empty one (#23994)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.knowledge as kn
import knowledge.metrics as kb_metrics
from auth_middleware import check_admin_permission

BASE = "/api/knowledge_base"
ENDPOINTS = {
    "entries": "/entries",
    "categories": "/categories",
    "detailed_stats": "/detailed_stats",
    "facts_by_category": "/facts/by_category",
}


@pytest.fixture
def counter(monkeypatch):
    counted = MagicMock()
    monkeypatch.setattr(kb_metrics, "autobot_kb_degradation_total", counted)
    return counted


@pytest.fixture
def get(monkeypatch, counter):
    """GET one of the routes, served by the given knowledge base."""
    app = FastAPI()
    app.include_router(kn.router, prefix=BASE)
    app.dependency_overrides[check_admin_permission] = lambda: True
    client = TestClient(app)

    def request(endpoint, kb):
        monkeypatch.setattr(kn, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
        return client.get(BASE + ENDPOINTS[endpoint])

    return request


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_not_initialised_is_a_503_and_counted_once(get, counter, endpoint):
    response = get(endpoint, None)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "KB_INIT_FAILED"
    counter.labels.assert_called_once_with(endpoint=endpoint, reason="kb_uninit")


@pytest.mark.parametrize(
    "endpoint, reader", [("entries", "get_facts_page"), ("facts_by_category", "_fetch_category_fact_ids")]
)
def test_a_failed_read_is_a_503_that_keeps_the_cause_out_of_the_answer(get, counter, monkeypatch, endpoint, reader):
    monkeypatch.setattr(kn, reader, AsyncMock(side_effect=ConnectionError("host and port")))
    monkeypatch.setattr(kn, "_check_facts_cache", AsyncMock(return_value=(None, "key")))

    response = get(endpoint, SimpleNamespace())

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "KB_READ_FAILED"
    assert "host and port" not in response.text
    counter.labels.assert_called_once_with(endpoint=endpoint, reason="redis_down")


def test_an_initialised_empty_knowledge_base_answers_empty_and_not_degraded(get, counter, monkeypatch):
    kb = SimpleNamespace(get_stats=AsyncMock(return_value={"initialized": True, "categories": []}))
    monkeypatch.setattr(kn, "get_facts_page", AsyncMock(return_value=(0, [])))
    monkeypatch.setattr(kn, "fact_rows", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        "services.knowledge.doc_indexer.get_doc_indexer_service",
        lambda: SimpleNamespace(initialize=AsyncMock(return_value=False)),
    )

    answers = {endpoint: get(endpoint, kb) for endpoint in ("entries", "categories", "detailed_stats")}

    assert [answer.status_code for answer in answers.values()] == [200, 200, 200]
    assert answers["entries"].json()["entries"] == []
    assert answers["categories"].json()["degraded"] is False
    assert answers["detailed_stats"].json()["degraded"] is False
    counter.labels.assert_not_called()
