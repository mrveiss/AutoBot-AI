# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bug prediction reads only the selected source's clone (#18030, #20513), and says how much of it (#24591).

The routes took ``path="."`` and scanned the server's working directory whatever source the page
had selected. Each test names one way that could come back.
"""

from __future__ import annotations

import asyncio
import subprocess
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import analytics_bug_prediction as mod
from api.analytics_bug_prediction_cache import cache_key_for
from api.analytics_bug_prediction_coverage import find_files, prediction_snapshot, trend_data_points
from api.analytics_bug_prediction_scope import scan_root, scoped_key
from api.codebase_analytics.endpoints import shared
from api.source_scope import source_scoped_prefix
from autobot_shared.eventually import eventually
from autobot_shared.paths import scrubbed_git_env
from autobot_shared.status_enums import Severity

#: Routes that are not about one source: a task id, the static factor list, the stuck-task reset.
_NOT_SOURCE_SCOPED = {
    "/bug-prediction/status/{task_id}",
    "/bug-prediction/factors",
    "/bug-prediction/tasks/clear-stuck",
}


def _routes():
    return [r for r in mod.router.routes if getattr(r, "dependant", None) and r.path not in _NOT_SOURCE_SCOPED]


def test_every_source_scoped_route_requires_source_id_and_takes_no_path():
    routes = _routes()
    assert len(routes) >= 9  # a walk that finds fewer has stopped seeing the routes
    for route in routes:
        query = {q.name: q for q in route.dependant.query_params}
        assert "source_id" in query and query["source_id"].field_info.is_required(), route.path
        assert "path" not in query, route.path


@pytest.fixture
def clone(tmp_path):
    root = tmp_path / "clone"
    root.mkdir()
    (root / "a.py").write_text("def f():\n    if True:\n        return 1\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("x = 1\n", encoding="utf-8")
    return root


@pytest.fixture
def registered(clone):
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=clone)):
        yield clone


@pytest.mark.asyncio
async def test_a_scan_reports_only_files_under_the_clone(registered):
    with patch.object(mod, "_safe_store_prediction_history", AsyncMock()):
        result = await mod._run_bug_analysis("src-1", "*.py", 100)
    assert [f["file_path"] for f in result["files"]] == ["a.py"]


@pytest.mark.asyncio
async def test_git_history_is_read_in_the_clone_not_the_working_directory(registered):
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(b"", b""))
    proc.returncode = 0
    with patch.object(mod, "start_git", AsyncMock(return_value=proc)) as start:
        await mod.get_git_bug_history(registered)
        await mod.get_file_change_frequency(registered)
    assert [call.kwargs["cwd"] for call in start.await_args_list] == [
        registered,
        registered,
    ]


@pytest.mark.asyncio
async def test_an_unresolvable_source_is_a_404_not_a_scan_of_the_install():
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=None)):
        with pytest.raises(shared.UnresolvedSourceError):
            await scan_root("missing")


@pytest.mark.asyncio
async def test_a_missing_clone_directory_is_an_error(tmp_path):
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=tmp_path / "gone")):
        with pytest.raises(shared.UnresolvedSourceError):
            await scan_root("src-1")


@pytest.mark.asyncio
async def test_the_file_route_refuses_a_path_outside_the_clone(registered):
    for escape in ("../outside.py", "/etc/hostname"):
        with pytest.raises(HTTPException) as err:
            await mod.get_file_risk(escape, source_id="src-1", admin_check=True)
        assert 400 <= err.value.status_code < 500


@pytest.mark.asyncio
async def test_the_file_route_scores_a_file_inside_the_clone(registered):
    with patch.object(mod, "_safe_store_prediction_history", AsyncMock()):
        body = await mod.get_file_risk("a.py", source_id="src-1", admin_check=True)
    assert body["status"] == "success" and body["file_path"] == "a.py"


def test_cache_and_history_keys_differ_per_source():
    assert cache_key_for("a", "*.py", 10) != cache_key_for("b", "*.py", 10)
    assert scoped_key(mod._PREDICTION_HISTORY_KEY, "a") != scoped_key(mod._PREDICTION_HISTORY_KEY, "b")
    with pytest.raises(ValueError):
        scoped_key(mod._PREDICTION_HISTORY_KEY, "")


# --- #22085 review: containment, isolation between sources, and the routes themselves ---------------------


def test_a_symlink_to_a_file_outside_the_clone_is_not_analysed(registered, tmp_path):
    (registered / "link.py").symlink_to(tmp_path / "outside.py")
    outside_dir = tmp_path / "elsewhere"
    outside_dir.mkdir()
    (outside_dir / "deep.py").write_text("y = 2\n", encoding="utf-8")
    (registered / "linked_dir").symlink_to(outside_dir, target_is_directory=True)

    found = [p.name for p in find_files(registered, "*.py", 100)[0]]

    assert found == ["a.py"]


class _FakeRedis:
    """Just the commands the bug-prediction module uses, one dict per key."""

    def __init__(self):
        self.values, self.sorted, self.lists = {}, {}, {}

    def setex(self, key, _ttl, value):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def zadd(self, key, mapping):
        self.sorted.setdefault(key, {}).update(mapping)

    def zremrangebyrank(self, key, start, stop):
        pass

    def zrangebyscore(self, key, low, high):
        return [m for m, score in self.sorted.get(key, {}).items() if low <= score <= high]

    def lpush(self, key, value):
        self.lists.setdefault(key, []).insert(0, value)

    def ltrim(self, key, start, stop):
        pass


@pytest.fixture
def redis():
    fake = _FakeRedis()
    with (
        patch.object(mod, "get_redis_client", return_value=fake),
        patch("api.analytics_bug_prediction_cache.get_redis_client", return_value=fake),
        patch("autobot_shared.redis_client.get_redis_client", return_value=fake),
    ):
        yield fake


@pytest.mark.asyncio
async def test_source_a_cache_is_invisible_to_source_b(redis):
    await mod.set_cached_prediction("A", "*.py", 10, {"files": [1]})
    assert await mod.get_cached_prediction("A", "*.py", 10) == {"files": [1]}
    assert await mod.get_cached_prediction("B", "*.py", 10) is None


@pytest.mark.asyncio
async def test_source_a_history_is_invisible_to_source_b(redis):
    await mod._store_prediction_history("A", 1, 0, {"low": 1}, [{"risk_score": 5}])
    assert len(await mod._get_prediction_history(30, "A")) == 1
    assert await mod._get_prediction_history(30, "B") == []


@pytest.mark.asyncio
async def test_a_recorded_bug_lands_under_its_own_source_key(redis):
    await mod.record_bug(
        source_id="A", admin_check=True, file_path="a.py", description="d", severity=Severity.LOW.value
    )
    assert list(redis.lists) == [scoped_key("bug_prediction:recorded_bugs", "A")]
    assert scoped_key("bug_prediction:recorded_bugs", "B") not in redis.lists


@pytest.mark.asyncio
async def test_start_and_cached_use_the_per_source_task_pointer(registered):
    prefix = source_scoped_prefix(mod._REDIS_PREFIX, "A")
    task = MagicMock(id="t1")
    with (
        patch.object(mod, "store_latest_task_id", AsyncMock()) as store,
        patch.object(mod.run_bug_prediction_analysis, "delay", MagicMock(return_value=task)),
    ):
        await mod.start_bug_analysis(source_id="A", admin_check=True, include_pattern="*.py", limit=1)
    store.assert_awaited_once_with(prefix, "t1")
    with patch("utils.celery_task_status.get_latest_task_result", AsyncMock(return_value=None)) as read:
        await mod.get_cached_bug_prediction(source_id="A")
    read.assert_awaited_once_with(prefix)
    assert source_scoped_prefix(mod._REDIS_PREFIX, "B") != prefix


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from auth_middleware import check_admin_permission

    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[shared.require_source_access] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("route", ["analyze", "cached", "high-risk", "heatmap", "trends", "summary", "file/a.py"])
def test_a_request_without_source_id_is_a_4xx_through_the_route(route):
    assert _client().get(f"/bug-prediction/{route}").status_code == 422


@pytest.mark.parametrize("route", ["analyze", "high-risk", "heatmap", "summary", "file/a.py"])
def test_a_source_with_no_checkout_is_a_404_through_the_route(route):
    with patch.object(shared, "resolve_source_root", AsyncMock(return_value=None)):
        response = _client().get(f"/bug-prediction/{route}", params={"source_id": "missing"})
    assert response.status_code == 404


# --- #24591: a run that stops at its limit counts every matching file and says so -----------------------------

_FILES = 5
_LIMIT = 2


@pytest.fixture
def large_source(tmp_path):
    for number in range(_FILES):
        (tmp_path / f"module_{number}.py").write_text("x = 1\n", encoding="utf-8")
    with (
        patch.object(shared, "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, "get_cached_prediction", AsyncMock(return_value=None)),
        patch.object(mod, "set_cached_prediction", AsyncMock()),
    ):
        yield tmp_path


async def _analyze(limit):
    with patch.object(mod, "_safe_store_prediction_history", AsyncMock()) as store:
        body = await mod.predict_bug_risk_for_codebase(
            source_id="src-1", admin_check=True, include_pattern="*.py", limit=limit, refresh=False
        )
        await asyncio.sleep(0)  # the history is stored by a task of its own
    return body, store


@pytest.mark.asyncio
async def test_a_source_larger_than_the_limit_is_reported_as_partly_covered(large_source):
    body, store = await _analyze(_LIMIT)

    assert (body["total_files"], body["analyzed_files"], body["partial"]) == (_FILES, _LIMIT, True)
    assert store.await_args.kwargs["total_files"] == _FILES
    assert len(store.await_args.kwargs["analyzed_files"]) == _LIMIT


@pytest.mark.asyncio
async def test_a_source_within_the_limit_is_reported_as_covered(large_source):
    body, _store = await _analyze(_FILES)

    assert (body["total_files"], body["analyzed_files"], body["partial"]) == (_FILES, _FILES, False)


def test_the_count_goes_past_the_limit(tmp_path):
    for number in range(_FILES):
        (tmp_path / f"module_{number}.py").write_text("x = 1\n", encoding="utf-8")

    files, total = find_files(tmp_path, "*.py", _LIMIT)

    assert (len(files), total) == (_LIMIT, _FILES)


def test_an_older_history_entry_is_told_apart_and_left_as_stored():
    older = {"timestamp": "t1", "total_files": _LIMIT}
    newer = prediction_snapshot(datetime(2027, 1, 2, tzinfo=timezone.utc), _FILES, _LIMIT, 0, {}, 0.0)

    first, second = trend_data_points([older, newer])

    assert (first["total_files"], first["analyzed_files"]) == (None, _LIMIT)
    assert (second["total_files"], second["analyzed_files"]) == (_FILES, _LIMIT)
    assert older == {"timestamp": "t1", "total_files": _LIMIT}


# --- #24591: without a limit or a pattern, every code file is judged --------------------------------------


def _with_other_code(root):
    (root / "web").mkdir()
    (root / "web" / "App.vue").write_text("<script>\n</script>\n", encoding="utf-8")
    (root / "web" / "api.ts").write_text("export const a = 1\n", encoding="utf-8")
    (root / "notes.md").write_text("# notes\n", encoding="utf-8")


def test_the_default_files_are_the_code_files_of_the_source(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _with_other_code(tmp_path)

    files, total = find_files(tmp_path)

    assert sorted(path.name for path in files) == ["App.vue", "a.py", "api.ts"]
    assert total == 3


@pytest.mark.asyncio
async def test_without_a_limit_every_file_is_analysed_and_the_history_says_which(large_source):
    body, store = await _analyze(None)

    assert (body["total_files"], body["analyzed_files"], body["partial"]) == (_FILES, _FILES, False)
    assert len(body["files"]) == _FILES
    assert store.await_args.kwargs["file_set"] == "*.py"


def _risky_file_last(root):
    """A source whose one complex file the walk reaches after the plain ones."""
    for number in range(_FILES):
        (root / f"plain_{number}.py").write_text("x = 1\n", encoding="utf-8")
    (root / "zz").mkdir()
    deep = "".join("    " * depth + "if x:\n" for depth in range(8)) + "def f():\n    pass\n" * 300
    (root / "zz" / "risky.py").write_text(deep, encoding="utf-8")


@pytest.mark.asyncio
async def test_high_risk_and_heatmap_judge_every_file_before_they_cut(tmp_path):
    _risky_file_last(tmp_path)
    with (
        patch.object(shared, "resolve_source_root", AsyncMock(return_value=tmp_path)),
        patch.object(mod, "get_cached_prediction", AsyncMock(return_value=None)),
        patch.object(mod, "get_latest_task_result", AsyncMock(return_value=None)),
    ):
        high = await mod.get_high_risk_files(
            source_id="src-1", admin_check=True, threshold=0, limit=1, include_pattern=None
        )
        heat = await mod.get_risk_heatmap(
            source_id="src-1", admin_check=True, grouping="flat", include_pattern=None, limit=1
        )

    assert [f["file_path"] for f in high["files"]] == ["zz/risky.py"]
    assert high["high_risk_count"] == _FILES + 1
    assert [f["name"] for f in heat["data"]] == ["zz/risky.py"]
    assert (heat["total_files"], heat["analyzed_files"], heat["partial"]) == (_FILES + 1, _FILES + 1, False)


@pytest.mark.asyncio
async def test_high_risk_takes_the_stored_full_result_while_there_is_one(large_source):
    stored = {"files": [{"file_path": "stored.py", "risk_score": 90}], "total_files": 1}
    with (
        patch.object(mod, "get_cached_prediction", AsyncMock(return_value=stored)) as cached,
        patch.object(mod, "_judge_files", AsyncMock()) as judge,
    ):
        body = await mod.get_high_risk_files(
            source_id="src-1", admin_check=True, threshold=60, limit=5, include_pattern=None
        )

    assert [f["file_path"] for f in body["files"]] == ["stored.py"]
    cached.assert_awaited_once_with("src-1", None, None)
    judge.assert_not_awaited()


def test_a_trend_compares_only_entries_made_from_the_same_files():
    older = {"timestamp": "t1", "total_files": 2, "average_risk_score": 10.0}
    newer = prediction_snapshot(datetime(2027, 1, 2, tzinfo=timezone.utc), 9, 9, 0, {}, 50.0)

    metrics = mod._calculate_trend_metrics([older, newer])

    assert [point["file_set"] for point in metrics["data_points"]] == [None, "code"]
    assert metrics["summary"]["data_point_count"] == 1
    assert metrics["summary"]["risk_change_percentage"] == 0


def test_a_run_that_stopped_at_a_limit_is_a_point_and_no_part_of_the_trend():
    at = datetime(2027, 1, 2, tzinfo=timezone.utc)
    full = prediction_snapshot(at, 9, 9, 0, {}, 20.0)
    limited = prediction_snapshot(at, 9, 2, 0, {}, 80.0)

    metrics = mod._calculate_trend_metrics([full, limited])

    assert [point["analyzed_files"] for point in metrics["data_points"]] == [9, 2]
    assert metrics["summary"]["data_point_count"] == 1
    assert metrics["summary"]["overall_average_risk"] == 20.0
    assert mod._calculate_trend_metrics([limited])["summary"]["overall_average_risk"] is None


@pytest.mark.asyncio
async def test_a_run_whose_git_did_not_finish_is_no_whole_run_and_no_part_of_the_trend(large_source):
    with (
        patch.object(mod, "get_git_bug_history", AsyncMock(return_value=None)),
        patch.object(mod, "_persist_prediction_to_redis", AsyncMock()) as persist,
        patch.object(mod, "get_redis_client", MagicMock()),
    ):
        result = await mod._run_bug_analysis("src-1")
        await eventually(lambda: persist.await_count == 1)
    entry = persist.await_args.args[2]
    full = prediction_snapshot(datetime(2027, 1, 2, tzinfo=timezone.utc), _FILES, _FILES, 0, {}, 50.0)

    metrics = mod._calculate_trend_metrics([full, entry])

    assert result["files"] and result["whole_source"] is False
    assert len(metrics["data_points"]) == 2
    assert (metrics["summary"]["data_point_count"], metrics["summary"]["overall_average_risk"]) == (1, 50.0)


@pytest.mark.asyncio
async def test_a_git_that_does_not_finish_is_unknown_and_one_that_refuses_is_empty(tmp_path):
    proc = MagicMock(returncode=128, communicate=AsyncMock(return_value=(b"", b"")))
    with (
        patch.object(mod, "start_git", AsyncMock(return_value=proc)),
        patch.object(mod, "kill_and_reap", AsyncMock()) as stopped,
    ):
        assert await mod.get_git_bug_history(tmp_path) == {}
        proc.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        assert await mod.get_git_bug_history(tmp_path) is None

    stopped.assert_awaited_once()


def _git(root, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        env=scrubbed_git_env(),
        check=True,
    )


@pytest.mark.asyncio
async def test_the_bug_history_counts_every_file_of_every_commit_that_names_one_word(tmp_path):
    def commit(message, *names):
        for name in names:
            path = tmp_path / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(message, encoding="utf-8")
        _git(tmp_path, "add", "-A")
        _git(tmp_path, "commit", "-q", "-m", message)

    def history():
        _git(tmp_path, "init", "-q")
        commit("Fix the parser", "a.py", "web/b.ts", "\u0101.py")
        commit("BUG in a/b", "a.py")
        commit("add a feature", "c.py")

    await asyncio.to_thread(history)

    assert await mod.get_git_bug_history(tmp_path) == {"a.py": 2, "web/b.ts": 1, "\u0101.py": 1}
    assert (await mod.get_file_change_frequency(tmp_path))["c.py"] == 1


def test_a_file_that_is_gone_when_it_is_judged_is_left_out_and_the_rest_is_judged(tmp_path):
    (tmp_path / "here.py").write_text("x = 1\n", encoding="utf-8")

    judged = mod._analyze_chunk([tmp_path / "gone.py", tmp_path / "here.py"], tmp_path, {}, {})

    assert [f["file_path"] for f in judged] == ["here.py"]


@pytest.mark.asyncio
async def test_high_risk_takes_a_queued_run_of_the_whole_source(large_source):
    stored = {"files": [{"file_path": "queued.py", "risk_score": 90}], "total_files": 1, "whole_source": True}
    latest = {"result": stored, "completed_at": "2027-01-02T00:00:00+00:00"}
    with (
        patch.object(mod, "get_latest_task_result", AsyncMock(return_value=latest)),
        patch.object(mod, "predates_last_sync", AsyncMock(return_value=False)),
        patch.object(mod, "_judge_files", AsyncMock(return_value=([], 0, True))) as judge,
    ):
        taken = await mod._all_files_judged("src-1", None)
        judge.assert_not_awaited()
        stored["whole_source"] = False
        await mod._all_files_judged("src-1", None)

    assert taken == (stored["files"], 1)
    judge.assert_awaited_once()
