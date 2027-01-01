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
from testkit.fake_analysis_redis import FakeAnalysisRedis, analysis_record
from testkit.fake_redis_pipeline import FakeAsyncPipeline
from tests.conftest import load_real_auth_middleware

_V_LOOKUP = store.analysis_lookup_key("v.py")  # the pointer field a named v.py analysis is keyed by


@pytest.fixture
def fake():
    redis = FakeAnalysisRedis()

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


_record = analysis_record


def _own_background_tasks():
    """The retained background tasks that belong to THIS test's loop.

    ``pending_background_tasks()`` is process-wide: a task another test left on its
    already-closed loop stays in the set, and ``asyncio.gather`` refuses a task from
    a different loop (#23520).
    """
    loop = asyncio.get_running_loop()
    return [task for task in pending_background_tasks() if task.get_loop() is loop]


def _save(analysis_id, **kwargs):
    record = _record(analysis_id, **kwargs)
    asyncio.run(store.save_analysis(record, record["code"]))


@pytest.mark.asyncio
async def test_analyze_records_the_inline_result_in_the_store(fake):
    from api import code_intelligence

    request = SimpleNamespace(code="def f():\n    pass\n", language=None, filename="x.py")
    response = await code_intelligence.analyze_code_anti_patterns(request, admin_check=True)
    await asyncio.gather(*_own_background_tasks())  # the history write is scheduled, not awaited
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
        assert returned is response and _own_background_tasks()
        release.set()
        await asyncio.gather(*_own_background_tasks())


@pytest.mark.asyncio
async def test_a_failing_history_write_neither_fails_the_response_nor_leaks_the_task():
    async def _boom(record, code):
        raise RuntimeError("redis down")

    response = SimpleNamespace(body=json.dumps(_record("bad")).encode("utf-8"))
    with patch.object(store, "_write_record", _boom):
        assert await store.save_inline_analysis(response, "code") is response
        await asyncio.gather(*_own_background_tasks())
    assert not _own_background_tasks()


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

    with patch.object(store, "list_summaries", _no_listing):
        assert client.post("/code-intelligence/compare", json={"file1": "a.py", "file2": "b.py"}).status_code == 200


def test_deleting_the_newest_analysis_points_the_filename_at_the_next_newest(client, fake):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    _save("v_old", code="old", filename="v.py", when=older)
    _save("v_new", code="new", filename="v.py")
    _save("w1", filename="w.py")
    client.delete("/code-intelligence/analysis/v_new")
    assert fake.data[store.ANALYSIS_LATEST_KEY][_V_LOOKUP] == "v_old"  # repointed by the delete, not healed by compare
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
    assert "stale" in fake.index and store.analysis_lookup_key("s.py") in fake.data[store.ANALYSIS_LATEST_KEY]
    assert client.get("/code-intelligence/history").json() == {"analyses": []}
    assert "stale" not in fake.index
    assert store.ANALYSIS_SUMMARY_KEY not in fake.data or "stale" not in fake.data[store.ANALYSIS_SUMMARY_KEY]
    assert store.analysis_lookup_key("s.py") not in fake.data.get(store.ANALYSIS_LATEST_KEY, {})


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
    monkeypatch.setattr("services.mcp_admin_access.warn_if_key_without_session", lambda _request: None)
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
    assert fake.data[store.ANALYSIS_LATEST_KEY][_V_LOOKUP] == "v_old"
    del fake.data[store._key("v_old")]
    assert await store.get_latest_for_file("v.py") is None
    assert _V_LOOKUP not in fake.data[store.ANALYSIS_LATEST_KEY]


async def test_a_repoint_never_overwrites_a_newer_save(fake):
    older = datetime.now(tz=timezone.utc) - timedelta(hours=1)
    await _asave("v_old", filename="v.py", when=older)
    await _asave("v_new", filename="v.py")
    candidate = json.loads(fake.data[store.ANALYSIS_SUMMARY_KEY]["v_old"])
    await store._set_latest_unless_newer(fake, _V_LOOKUP, candidate, {"v_gone"})
    assert fake.data[store.ANALYSIS_LATEST_KEY][_V_LOOKUP] == "v_new"
    await store._set_latest_unless_newer(fake, _V_LOOKUP, candidate, {"v_new"})
    assert fake.data[store.ANALYSIS_LATEST_KEY][_V_LOOKUP] == "v_old"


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
    assert fake.data[store.ANALYSIS_LATEST_KEY][_V_LOOKUP] == "v_racing"


async def test_history_reads_summaries_with_one_client_and_no_payload_mget(fake):
    for i in range(3):
        await _asave(f"h{i}")
    fake.mget_calls = 0
    acquired = []
    real = store._redis

    async def counting():
        acquired.append(1)
        return await real()

    with patch.object(store, "_redis", counting):
        assert len(await store.list_summaries(limit=10)) == 3
    assert fake.mget_calls == 0 and len(acquired) == 1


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
    _save("1", code="a\nb\n" + "x\n" * 5, filename="n.py")  # same first 4 chars, different later lines
    _save("2", code="a\nb\n" + "y\n" * 5, filename="m.py")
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

    _save("x")  # history reads summaries only for indexed ids, so one must exist for hmget to be reached
    with patch.object(fake, "get", _boom), patch.object(fake, "hmget", _boom):
        assert client.get("/code-intelligence/analysis/x").status_code == 503
        assert client.get("/code-intelligence/history").status_code == 503


def test_a_named_inline_file_and_an_unnamed_analysis_stay_distinct(client):
    """The display label ``inline`` of an unnamed analysis never becomes the identity of a file called ``inline``."""
    named = {**_record("named-1", code="named\n", filename="inline"), "named": True}
    unnamed = {**_record("unnamed-1", code="unnamed\n", filename="inline"), "named": False}
    asyncio.run(store.save_analysis(named, named["code"]))
    asyncio.run(store.save_analysis(unnamed, unnamed["code"]))  # the newer one

    assert asyncio.run(store.get_latest_for_file("inline"))["id"] == "named-1"  # the real file wins its own name
    assert asyncio.run(store.get_latest_for_file("other.py")) is None
    entries = {a["id"]: a["filename"] for a in client.get("/code-intelligence/history").json()["analyses"]}
    assert entries == {"named-1": "inline", "unnamed-1": None}  # a real name is shown; an unnamed one has none


def test_deleting_the_named_inline_file_leaves_the_unnamed_analysis_resolvable(client):
    named = {**_record("named-1", code="named\n", filename="inline"), "named": True}
    unnamed = {**_record("unnamed-1", code="unnamed\n", filename="inline"), "named": False}
    asyncio.run(store.save_analysis(named, named["code"]))
    asyncio.run(store.save_analysis(unnamed, unnamed["code"]))

    assert client.delete("/code-intelligence/analysis/named-1").status_code == 200

    assert asyncio.run(store.get_latest_for_file("inline"))["id"] == "unnamed-1"  # falls back to the unnamed label


@pytest.mark.asyncio
async def test_analyze_stores_whether_the_caller_named_the_file(fake):
    from api import code_intelligence

    for name, expected in (("inline", True), (None, False)):
        request = SimpleNamespace(code="x = 1\n", language=None, filename=name)
        response = await code_intelligence.analyze_code_anti_patterns(request, admin_check=True)
        await asyncio.gather(*_own_background_tasks())
        assert (await store.get_analysis(json.loads(response.body)["id"]))["named"] is expected
