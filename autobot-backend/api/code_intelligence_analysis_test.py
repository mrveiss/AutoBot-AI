# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The analysis store and its routes: history, get, delete, trends, compare (#18748)."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api as api_pkg
from api import code_intelligence_analysis as mod
from api import code_intelligence_analysis_store as store
from auth_middleware import check_admin_permission
from autobot_shared.async_compat import pending_background_tasks
from autobot_shared.status_enums import Severity
from testkit.fake_redis_pipeline import FakeAsyncPipeline
from tests.conftest import load_real_auth_middleware


class _FakeRedis:
    """Async stand-in for the Redis calls the store makes; it models key types like the server (WRONGTYPE)."""

    def __init__(self):
        self.data, self.ttls = {}, {}

    def _of(self, key, kind):
        if key in self.data and not isinstance(self.data[key], kind):
            raise RuntimeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return self.data.setdefault(key, kind())

    @property
    def values(self):
        return {k: v for k, v in self.data.items() if isinstance(v, str)}

    @property
    def index(self):
        return self.data.get(store.ANALYSIS_INDEX_KEY, {})

    def pipeline(self, transaction=True):
        return FakeAsyncPipeline(self, transaction=transaction)

    async def eval(self, script, numkeys, key, arg):
        """Emulates the two store scripts (each atomic, as on the server)."""
        z = self._of(key, dict)
        ordered = sorted(z, key=z.get)
        if script is store._TRIM_LUA:
            picked = ordered[: max(len(z) - int(arg), 0)]
        elif script is store._EXPIRE_LUA:
            picked = [k for k in ordered if z[k] <= float(arg)]
        else:
            raise AssertionError("unexpected script")
        for k in picked:
            del z[k]
        return picked

    async def set(self, key, value, ex=None):
        self.data[key], self.ttls[key] = value, ex

    async def get(self, key):
        return self._of(key, str) if key in self.data else None

    async def delete(self, *keys):
        return sum(1 for k in keys if self.data.pop(k, None) is not None)

    async def expire(self, key, seconds):
        self.ttls[key] = seconds

    async def zadd(self, key, mapping):
        self._of(key, dict).update(mapping)

    async def zrem(self, key, *members):
        for m in members:
            self._of(key, dict).pop(m, None)

    async def zcard(self, key):
        return len(self._of(key, dict))

    async def zrange(self, key, start, stop):
        z = self._of(key, dict)
        return sorted(z, key=z.get)[start : stop + 1]

    async def zrevrange(self, key, start, stop):
        z = self._of(key, dict)
        return sorted(z, key=z.get, reverse=True)[start : stop + 1]

    async def zrevrangebyscore(self, key, high, low, start=0, num=None):
        z = self._of(key, dict)
        return [k for k in sorted(z, key=z.get, reverse=True) if z[k] >= low][start : start + num]

    async def zrangebyscore(self, key, low, high):
        z = self._of(key, dict)
        return [k for k in sorted(z, key=z.get) if z[k] <= high]

    async def zremrangebyscore(self, key, low, high):
        z = self._of(key, dict)
        for k in [k for k in z if z[k] <= high]:
            del z[k]

    async def hset(self, key, field, value):
        self._of(key, dict)[field] = value

    async def hget(self, key, field):
        return self._of(key, dict).get(field)

    async def hmget(self, key, fields):
        return [self._of(key, dict).get(f) for f in fields]

    async def hdel(self, key, *fields):
        for f in fields:
            self._of(key, dict).pop(f, None)

    async def mget(self, keys):
        self.mget_calls = getattr(self, "mget_calls", 0) + 1
        return [self._of(k, str) if k in self.data else None for k in keys]

    async def hvals(self, key):
        return list(self._of(key, dict).values())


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
        "issues": [{"severity": Severity.LOW.value, "category": "quality", "message": "m"}] * issues,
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
    response = await code_intelligence.analyze_code_anti_patterns(request, admin_check=True)
    await asyncio.gather(*pending_background_tasks())  # the history write is scheduled, not awaited
    body = json.loads(response.body)
    stored = await store.get_analysis(body["id"])
    assert stored["code"] == request.code and stored["quality_score"] == body["quality_score"]
    assert fake.ttls[store._key(body["id"])] == store.ANALYSIS_RETENTION_SECONDS


@pytest.mark.asyncio
async def test_a_hanging_history_write_does_not_delay_the_analyze_response():
    release = asyncio.Event()

    async def _hang(record, code):
        await release.wait()

    response = SimpleNamespace(body=json.dumps(_record("slow")).encode("utf-8"))
    with patch.object(store, "_write_record", _hang):
        returned = await asyncio.wait_for(store.save_inline_analysis(response, "code"), timeout=1)
        assert returned is response and pending_background_tasks()
        release.set()
        await asyncio.gather(*pending_background_tasks())


@pytest.mark.asyncio
async def test_a_failing_history_write_neither_fails_the_response_nor_leaks_the_task():
    async def _boom(record, code):
        raise RuntimeError("redis down")

    response = SimpleNamespace(body=json.dumps(_record("bad")).encode("utf-8"))
    with patch.object(store, "_write_record", _boom):
        assert await store.save_inline_analysis(response, "code") is response
        await asyncio.gather(*pending_background_tasks())
    assert not pending_background_tasks()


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
    rows = [store.summarize(_record("n"), 2.0), store.summarize(_record("o", when=old), 1.0)]
    points = mod.build_trends(rows)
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


def test_compare_rejects_a_filename_over_the_cap_on_either_side(client):
    too_long = "f" * (store.ANALYSIS_MAX_FILENAME_CHARS + 1)
    assert client.post("/code-intelligence/compare", json={"file1": too_long, "file2": "y"}).status_code == 422
    assert client.post("/code-intelligence/compare", json={"file1": "x", "file2": too_long}).status_code == 422


def test_compare_accepts_filenames_exactly_at_the_cap(client):
    at_cap = "f" * store.ANALYSIS_MAX_FILENAME_CHARS
    other = "g" * store.ANALYSIS_MAX_FILENAME_CHARS
    assert client.post("/code-intelligence/compare", json={"file1": at_cap, "file2": other}).status_code == 404


def test_analyze_rejects_an_inline_filename_over_the_cap(fake):
    from api import code_intelligence
    from api.codebase_analytics.endpoints.shared import require_source_access

    app = FastAPI()
    app.include_router(code_intelligence.router, prefix="/code-intelligence")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[require_source_access] = lambda: None
    body = {"code": "a = 1\n", "filename": "f" * (store.ANALYSIS_MAX_FILENAME_CHARS + 1)}
    assert TestClient(app).post("/code-intelligence/analyze", json=body).status_code == 422


def test_every_route_requires_admin():
    paths = {r.path for r in mod.router.routes}
    assert paths == {"/history", "/analysis/{analysis_id}", "/trends", "/compare"}
    for route in mod.router.routes:
        assert any(d.call is check_admin_permission for d in route.dependant.dependencies), route.path


def test_no_aux_key_can_collide_with_a_record_key():
    aux = {store.ANALYSIS_INDEX_KEY, store.ANALYSIS_SUMMARY_KEY, store.ANALYSIS_LATEST_KEY}
    assert not any(key.startswith(store.ANALYSIS_KEY_PREFIX) for key in aux)
    assert store._key("index") not in aux


def test_a_record_with_the_id_index_neither_breaks_get_nor_wipes_the_index(client, fake):
    _save("index", code="named index")
    _save("other")
    assert client.get("/code-intelligence/analysis/index").json()["code"] == "named index"
    assert client.delete("/code-intelligence/analysis/index").status_code == 200
    assert [a["id"] for a in client.get("/code-intelligence/history").json()["analyses"]] == ["other"]


def test_compare_does_one_filename_lookup_per_side_without_listing_records(client):
    _save("a1", filename="a.py")
    _save("b1", filename="b.py")

    async def _no_listing(*args, **kwargs):
        raise AssertionError("compare must not scan the stored records")

    with patch.object(store, "list_analyses", _no_listing):
        assert client.post("/code-intelligence/compare", json={"file1": "a.py", "file2": "b.py"}).status_code == 200


def test_deleting_the_newest_analysis_points_the_filename_at_the_next_newest(client):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    _save("v_old", code="old", filename="v.py", when=older)
    _save("v_new", code="new", filename="v.py")
    _save("w1", filename="w.py")
    client.delete("/code-intelligence/analysis/v_new")
    body = client.post("/code-intelligence/compare", json={"file1": "w.py", "file2": "v.py"})
    assert body.status_code == 200
    client.delete("/code-intelligence/analysis/v_old")
    assert client.post("/code-intelligence/compare", json={"file1": "w.py", "file2": "v.py"}).status_code == 404


def test_trends_read_summaries_and_never_the_full_records(client):
    _save("s1", quality=50, issues=2)

    async def _no_full_read(*args, **kwargs):
        raise AssertionError("trends must not load full records")

    with patch.object(store, "get_analysis", _no_full_read):
        body = client.get("/code-intelligence/trends?days=7").json()
    assert body["trends"][0]["quality_score"] == 50.0 and body["trends"][0]["issues_count"] == 2


def test_entries_older_than_the_ttl_are_pruned_from_every_key(client, fake):
    long_ago = store._now() - store.ANALYSIS_RETENTION_SECONDS - 60
    with patch.object(store, "_now", lambda: long_ago):
        _save("stale", filename="s.py")
    assert "stale" in fake.index
    assert client.get("/code-intelligence/history").json() == {"analyses": []}
    assert "stale" not in fake.index
    assert store.ANALYSIS_SUMMARY_KEY not in fake.data or "stale" not in fake.data[store.ANALYSIS_SUMMARY_KEY]
    assert "s.py" not in fake.data.get(store.ANALYSIS_LATEST_KEY, {})


def test_history_skips_ids_whose_record_expired_first(client, fake):
    _save("kept")
    _save("lapsed")
    del fake.data[store._key("lapsed")]  # the record's own TTL fired; the index entry is still there
    assert [a["id"] for a in client.get("/code-intelligence/history").json()["analyses"]] == ["kept"]


def test_compare_of_a_file_with_itself_is_a_422(client):
    _save("self1", filename="inline")
    body = {"file1": "inline", "file2": "inline"}
    assert client.post("/code-intelligence/compare", json=body).status_code == 422


def test_an_unauthenticated_request_is_refused_without_the_admin_override(monkeypatch):
    real = load_real_auth_middleware()  # the suite stubs auth_middleware; the gate under test is the real one
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    # import_module rebinds the package attribute too; record both so monkeypatch undo restores them
    monkeypatch.setattr(api_pkg, "code_intelligence_analysis", mod, raising=False)
    monkeypatch.delitem(sys.modules, "api.code_intelligence_analysis", raising=False)
    route = importlib.import_module("api.code_intelligence_analysis")
    anonymous = AsyncMock(return_value=None)
    monkeypatch.setattr(real, "admit_opted_in_service", anonymous)
    monkeypatch.setattr(real, "resolve_human_user", anonymous)
    monkeypatch.setattr(real, "warn_if_key_without_session", lambda _request: None)
    app = FastAPI()
    app.include_router(route.router, prefix="/code-intelligence")
    assert TestClient(app).get("/code-intelligence/history").status_code in (401, 403)


async def _asave(analysis_id, **kwargs):
    record = _record(analysis_id, **kwargs)
    await store.save_analysis(record, record["code"])


async def test_a_dangling_latest_id_self_heals_to_the_newest_surviving_record(fake):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    await _asave("v_old", code="old", filename="v.py", when=older)
    await _asave("v_new", code="new", filename="v.py")
    del fake.data[store._key("v_new")]  # a racing delete left latest pointing at a record that is gone
    found = await store.get_latest_for_file("v.py")
    assert found["id"] == "v_old"
    assert fake.data[store.ANALYSIS_LATEST_KEY]["v.py"] == "v_old"
    del fake.data[store._key("v_old")]
    assert await store.get_latest_for_file("v.py") is None
    assert "v.py" not in fake.data[store.ANALYSIS_LATEST_KEY]


async def test_a_repoint_never_overwrites_a_newer_save(fake):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    await _asave("v_old", filename="v.py", when=older)
    await _asave("v_new", filename="v.py")
    candidate = json.loads(fake.data[store.ANALYSIS_SUMMARY_KEY]["v_old"])
    await store._set_latest_unless_newer(fake, "v.py", candidate, {"v_gone"})
    assert fake.data[store.ANALYSIS_LATEST_KEY]["v.py"] == "v_new"
    await store._set_latest_unless_newer(fake, "v.py", candidate, {"v_new"})
    assert fake.data[store.ANALYSIS_LATEST_KEY]["v.py"] == "v_old"


async def test_a_heal_never_overwrites_a_newer_concurrent_save(fake):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    await _asave("v_old", filename="v.py", when=older)
    await _asave("v_dead", filename="v.py")
    del fake.data[store._key("v_dead")]
    real_load = store._load

    async def _load_with_racing_save(redis, ids):
        if ids == ["v_old"]:  # a save lands after the heal read the summaries, before it writes
            await _asave("v_racing", filename="v.py", when=datetime.now(tz=timezone.utc) + timedelta(seconds=5))
        return await real_load(redis, ids)

    with patch.object(store, "_load", _load_with_racing_save):
        found = await store.get_latest_for_file("v.py")
    assert found["id"] == "v_old"
    assert fake.data[store.ANALYSIS_LATEST_KEY]["v.py"] == "v_racing"


async def test_history_reads_the_page_with_one_mget_and_one_client_acquisition(fake):
    for i in range(3):
        await _asave(f"h{i}")
    fake.mget_calls = 0
    acquired = []
    real = store._redis

    async def counting():
        acquired.append(1)
        return await real()

    with patch.object(store, "_redis", counting):
        assert len(await store.list_analyses(limit=10)) == 3
    assert fake.mget_calls == 1 and len(acquired) == 1


@pytest.fixture
def down():
    """The analysis store with Redis unreachable (circuit breaker open): the client factory yields None."""

    async def _none():
        return None

    with patch.object(store, "_redis", _none):
        yield


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/code-intelligence/analysis/x", None),
        ("delete", "/code-intelligence/analysis/x", None),
        ("get", "/code-intelligence/history", None),
        ("get", "/code-intelligence/trends", None),
        ("post", "/code-intelligence/compare", {"file1": "a.py", "file2": "b.py"}),
    ],
)
def test_every_route_answers_503_when_the_store_is_unavailable(client, down, method, path, body):
    response = getattr(client, method)(path, **({"json": body} if body else {}))
    assert response.status_code == 503


@pytest.mark.asyncio
async def test_a_save_with_the_store_unavailable_is_logged_and_does_not_raise(down):
    await store.save_analysis(_record("x"), "code")


def test_compare_runs_the_diff_off_the_event_loop_on_capped_input(client, fake):
    _save("1", code="a\n" * 10, filename="n.py")
    _save("2", code="a\n" * 10, filename="m.py")
    with (
        patch.object(store, "ANALYSIS_MAX_CODE_CHARS", 4),
        patch.object(mod.asyncio, "to_thread", wraps=mod.asyncio.to_thread) as offloaded,
    ):
        body = client.post("/code-intelligence/compare", json={"file1": "n.py", "file2": "m.py"}).json()
    assert offloaded.call_args.args[0] is mod.compare_stored_analyses
    assert body["similarity_percent"] == 100.0 and body["differences"]["added_lines"] == 0


def test_an_unnamed_analysis_can_be_compared_at_the_smallest_filename_cap(client):
    assert store.ANALYSIS_MAX_FILENAME_CHARS >= len(store.INLINE_FILENAME)
    _save("n", filename=store.INLINE_FILENAME)
    _save("m", filename="m.py")
    with patch.object(store, "ANALYSIS_MAX_FILENAME_CHARS", len(store.INLINE_FILENAME)):
        body = {"file1": store.INLINE_FILENAME, "file2": "m.py"}
        assert client.post("/code-intelligence/compare", json=body).status_code == 200


@pytest.mark.asyncio
async def test_a_failed_publish_leaves_no_orphan_record(fake):
    failing = FakeAsyncPipeline(fake, execute_error=RuntimeError("exec failed"))
    with patch.object(fake, "pipeline", lambda transaction=True: failing):
        await store.save_analysis(_record("half"), "code")  # logged, not raised
    assert store._key("half") not in fake.data and "half" not in fake.index


@pytest.mark.asyncio
async def test_the_trim_selects_and_removes_the_excess_in_one_step(fake):
    for n in range(3):
        await store.save_analysis(_record(f"t{n}", when=datetime.now(tz=timezone.utc) + timedelta(seconds=n)), "c")
    await store.delete_analysis("t0")  # a concurrent delete already brought the index within a cap of two
    with patch.object(store, "ANALYSIS_MAX_RECORDS", 2):
        await store._trim_index(fake)
    assert sorted(fake.index) == ["t1", "t2"]


@pytest.mark.parametrize("error", [ConnectionError, TimeoutError])
def test_a_redis_command_failing_on_connection_or_timeout_answers_503(client, fake, error):
    from redis import exceptions as redis_exc

    raised = {ConnectionError: redis_exc.ConnectionError, TimeoutError: redis_exc.TimeoutError}[error]

    async def _boom(*_a, **_k):
        raise raised("lost")

    _save("x")  # history reads records only for indexed ids, so one must exist for mget to be reached
    with patch.object(fake, "get", _boom), patch.object(fake, "mget", _boom):
        assert client.get("/code-intelligence/analysis/x").status_code == 503
        assert client.get("/code-intelligence/history").status_code == 503
