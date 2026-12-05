# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The analysis store and its routes: history, get, delete, trends, compare (#18748)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import code_intelligence_analysis as mod
from api import code_intelligence_analysis_store as store
from auth_middleware import check_admin_permission


class _FakeRedis:
    """Async stand-in for the handful of Redis calls the store makes."""

    def __init__(self):
        self.values, self.index, self.ttls = {}, {}, {}

    async def set(self, key, value, ex=None):
        self.values[key], self.ttls[key] = value, ex

    async def get(self, key):
        return self.values.get(key)

    async def delete(self, key):
        return 1 if self.values.pop(key, None) is not None else 0

    async def zadd(self, key, mapping):
        self.index.update(mapping)

    async def zrem(self, key, member):
        self.index.pop(member, None)

    async def zcard(self, key):
        return len(self.index)

    async def zrange(self, key, start, stop):
        return sorted(self.index, key=self.index.get)[start : stop + 1]

    async def zrevrange(self, key, start, stop):
        return sorted(self.index, key=self.index.get, reverse=True)[start : stop + 1]

    async def zrevrangebyscore(self, key, high, low, start=0, num=None):
        newest_first = sorted(self.index, key=self.index.get, reverse=True)
        return [k for k in newest_first if self.index[k] >= low][start : start + num]


@pytest.fixture
def fake():
    redis = _FakeRedis()

    async def _redis():
        return redis

    with patch.object(store, "_redis", _redis):
        yield redis


@pytest.fixture
def client(fake):
    app = FastAPI()
    app.include_router(mod.router, prefix="/code-intelligence")
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


def _record(analysis_id, code="a = 1\n", quality=80.0, issues=0, filename="f.py", when=None):
    stamp = (when or datetime.now(tz=timezone.utc)).isoformat()
    return {
        "id": analysis_id,
        "code": code,
        "language": "python",
        "filename": filename,
        "metrics": {"maintainability_index": quality},
        "quality_score": quality,
        "issues": [{"severity": "low", "category": "quality", "message": "m"}] * issues,
        "suggestions": [],
        "timestamp": stamp,
    }


def _save(analysis_id, **kwargs):
    record = _record(analysis_id, **kwargs)
    asyncio.run(store.save_analysis(record, record["code"]))


@pytest.mark.asyncio
async def test_analyze_records_the_inline_result_in_the_store(fake):
    from api import code_intelligence

    request = SimpleNamespace(code="def f():\n    pass\n", language=None, filename="x.py")
    response = await code_intelligence._analyze_and_record_inline(request)
    body = json.loads(response.body)
    stored = await store.get_analysis(body["id"])
    assert stored["code"] == request.code and stored["quality_score"] == body["quality_score"]
    assert fake.ttls[store._key(body["id"])] == store.ANALYSIS_RETENTION_SECONDS


@pytest.mark.asyncio
async def test_a_failing_store_does_not_fail_the_analysis():
    async def _boom():
        raise RuntimeError("redis down")

    with patch.object(store, "_redis", _boom):
        await store.save_analysis(_record("x"), "code")  # logged, not raised


def test_history_is_newest_first_and_limited(client):
    for n in range(3):
        _save(f"a{n}")
    body = client.get("/code-intelligence/history?limit=2").json()
    assert [a["id"] for a in body["analyses"]] == ["a2", "a1"]


def test_history_is_empty_without_analyses(client):
    assert client.get("/code-intelligence/history").json() == {"analyses": []}


def test_get_returns_the_record_and_404_for_unknown(client):
    _save("known", code="full code")
    assert client.get("/code-intelligence/analysis/known").json()["code"] == "full code"
    assert client.get("/code-intelligence/analysis/missing").status_code == 404


def test_delete_removes_record_and_index_entry_then_404s(client, fake):
    _save("gone")
    assert client.delete("/code-intelligence/analysis/gone").json() == {"status": "deleted", "id": "gone"}
    assert "gone" not in fake.index
    assert client.get("/code-intelligence/analysis/gone").status_code == 404
    assert client.delete("/code-intelligence/analysis/gone").status_code == 404


def test_the_oldest_records_are_dropped_past_the_count_cap(client, fake):
    with patch.object(store, "ANALYSIS_MAX_RECORDS", 2):
        for n in range(3):
            _save(f"c{n}")
    assert sorted(fake.index) == ["c1", "c2"]
    assert store._key("c0") not in fake.values


def test_trends_group_by_day(client):
    now = datetime.now(tz=timezone.utc)
    _save("t1", quality=60, issues=1, when=now)
    _save("t2", quality=80, issues=2, when=now)
    body = client.get("/code-intelligence/trends?days=7").json()
    assert body["trends"] == [
        {"date": now.date().isoformat(), "quality_score": 70.0, "health_score": 70.0, "issues_count": 3}
    ]


def test_trends_rejects_a_window_outside_the_bounds(client):
    assert client.get("/code-intelligence/trends?days=0").status_code == 422
    assert client.get("/code-intelligence/trends?days=366").status_code == 422


def test_build_trends_orders_days_oldest_first():
    old = datetime.now(tz=timezone.utc) - timedelta(days=2)
    points = mod.build_trends([_record("n"), _record("o", when=old)])
    assert [p["date"] for p in points] == sorted(p["date"] for p in points) and len(points) == 2


def test_compare_resolves_filenames_to_their_newest_analysis(client):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    _save("m_old", code="a\nb\nc\n", quality=70, filename="m.py", when=older)
    _save("m_new", code="a\nB\nc\nd\n", quality=75, filename="m.py")
    _save("n1", code="zzz", quality=60, filename="n.py")
    body = client.post("/code-intelligence/compare", json={"file1": "n.py", "file2": "m.py"}).json()
    assert body["differences"] == {"added_lines": 0, "removed_lines": 0, "modified_lines": 4}
    assert body["quality_change"] == 15.0 and body["similarity_percent"] == 0.0
    assert (body["file1"], body["file2"]) == ("n.py", "m.py")


def test_compare_reports_added_and_modified_lines():
    first = _record("1", code="a\nb\nc\n", quality=70)
    second = _record("2", code="a\nB\nc\nd\n", quality=75)
    result = mod.compare_stored_analyses("x", "y", first, second)
    assert result["differences"] == {"added_lines": 1, "removed_lines": 0, "modified_lines": 1}
    assert 0 < result["similarity_percent"] < 100 and result["quality_change"] == 5.0


def test_compare_does_not_take_an_analysis_id(client):
    _save("only-id", filename="real.py")
    _save("other", filename="other.py")
    body = {"file1": "only-id", "file2": "other.py"}
    assert client.post("/code-intelligence/compare", json=body).status_code == 404


def test_compare_404s_for_an_unknown_file_and_422s_on_an_empty_side(client):
    assert client.post("/code-intelligence/compare", json={"file1": "x", "file2": "y"}).status_code == 404
    assert client.post("/code-intelligence/compare", json={"file1": "", "file2": "y"}).status_code == 422


def test_every_route_requires_admin():
    paths = {r.path for r in mod.router.routes}
    assert paths == {"/history", "/analysis/{analysis_id}", "/trends", "/compare"}
    for route in mod.router.routes:
        assert any(d.call is check_admin_permission for d in route.dependant.dependencies), route.path
