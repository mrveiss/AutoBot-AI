# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The last finished result of each analysis is kept and served (#20491)."""

from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api import analytics_bug_prediction, analytics_quality, code_intelligence, source_scope
from api.codebase_analytics.endpoints import dependencies, duplicates, import_tree, last_results
from api.source_scope import cached_task_result
from autobot_shared.eventually import eventually
from autobot_shared.testfile_names import is_test_filename
from tasks import analytics_tasks
from tasks.analytics_tasks import _kept
from testkit.redis_standin import hand_out
from utils import celery_task_status
from utils import last_analysis_results as store
from utils.last_analysis_results import AnalysisSection

SECTION = AnalysisSection.DEPENDENCIES


@pytest.fixture
def redis(monkeypatch):
    client = fakeredis.aioredis.FakeRedis()
    hand_out(monkeypatch, client, store)
    return client


def _latest_task(monkeypatch, status):
    monkeypatch.setattr(celery_task_status, "get_latest_task_status", AsyncMock(return_value=status))


async def test_a_finished_result_is_readable_after_the_task_pointer_expired(redis, monkeypatch):
    await store.remember_result(SECTION, "src-a", {"modules": 3})
    _latest_task(monkeypatch, None)

    answer = await cached_task_result("dep_task:", "src-a", SECTION)

    assert (answer["status"], answer["modules"], answer["from_cache"]) == ("success", 3, True)
    assert "latest_run" not in answer
    assert await cached_task_result("dep_task:", "src-a") == {"status": "no_data"}


@pytest.mark.parametrize(
    "status,latest_run",
    [
        ({"status": "pending"}, "running"),
        ({"status": "running"}, "running"),
        ({"status": "failed", "error": "boom", "completed_at": None}, "failed"),
    ],
)
async def test_a_newer_run_leaves_the_last_finished_result_readable(redis, monkeypatch, status, latest_run):
    await store.remember_result(SECTION, "src-a", {"modules": 3})
    _latest_task(monkeypatch, status)

    answer = await cached_task_result("dep_task:", "src-a", SECTION)

    assert (answer["modules"], answer["latest_run"]) == (3, latest_run)


async def test_a_failed_run_with_nothing_kept_is_still_a_conflict(redis, monkeypatch):
    _latest_task(monkeypatch, {"status": "failed", "error": "boom", "completed_at": None})

    with pytest.raises(HTTPException) as caught:
        await cached_task_result("dep_task:", "src-a", SECTION)

    assert caught.value.status_code == 409


async def test_none_and_unreadable_are_different(redis, monkeypatch):
    assert await store.last_analysis_result(SECTION, "src-a") is None

    monkeypatch.setattr(redis, "get", AsyncMock(side_effect=ConnectionError("down")))
    with pytest.raises(store.LastResultUnreadable):
        await store.last_analysis_result(SECTION, "src-a")


async def test_a_store_that_fails_does_not_fail_the_analysis(redis, monkeypatch):
    monkeypatch.setattr(redis, "set", AsyncMock(side_effect=ConnectionError("down")))

    await store.remember_result(SECTION, "src-a", {"modules": 3})

    assert await store.last_analysis_result(SECTION, "src-a") is None


async def test_an_oversized_result_is_marked_and_not_cut(redis, monkeypatch):
    monkeypatch.setattr(store, "LAST_RESULT_MAX_BYTES", 200)

    await store.remember_result(SECTION, "src-a", {"blob": "x" * 500})

    kept = await store.last_analysis_result(SECTION, "src-a")
    assert kept.result is None and kept.completed_at


async def test_a_kept_result_expires_and_carries_its_statement(redis):
    await store.remember_result(SECTION, "src-a", {"truncated": True}, completed_at="2026-01-01T00:00:00+00:00")

    kept = await store.last_analysis_result(SECTION, "src-a")
    assert (kept.result, kept.completed_at) == ({"truncated": True}, "2026-01-01T00:00:00+00:00")
    assert 0 < await redis.ttl(store._key("src-a", SECTION)) <= store.LAST_RESULT_TTL_SECONDS


async def test_the_kept_copy_masks_credentials_quoted_from_the_source(redis):
    quoted = "-".join(["hunter2", "x9x9"])
    found = {
        "hardcoded_values": [
            {"variable_name": "DB_PASSWORD", "value": quoted, "context": f"DB_PASSWORD = '{quoted}'", "line": 3},
            {"variable_name": "PORT", "value": "8080", "context": "PORT = 8080", "line": 4},
        ],
        "findings": [{"file_path": "a.py", "current_code": f"password={quoted}"}],
    }

    await store.remember_result(AnalysisSection.ENVIRONMENT, "src-a", found)

    kept = (await store.last_analysis_result(AnalysisSection.ENVIRONMENT, "src-a")).result
    assert quoted not in str(kept)
    assert kept["hardcoded_values"][1] == found["hardcoded_values"][1]
    assert kept["hardcoded_values"][0]["line"] == 3 and kept["findings"][0]["file_path"] == "a.py"
    assert quoted in str(found), "the caller's answer is not changed"


async def test_forget_source_removes_that_source_only(redis):
    for section in AnalysisSection:
        await store.remember_result(section, "src-a", {"n": 1})
    await store.remember_result(SECTION, "src-b", {"n": 2})

    await store.forget_source("src-a")

    assert [key.decode() for key in await redis.keys()] == [store._key("src-b", SECTION)]


async def test_removing_a_source_removes_its_kept_results(redis, monkeypatch):
    from api.codebase_analytics import source_service

    for step in ("_purge_source_index", "_purge_source_graph", "_propose_run_record_removal"):
        monkeypatch.setattr(source_service, step, AsyncMock())
    await store.remember_result(SECTION, "src-a", {"n": 1})

    await source_service._clean_up_after_delete("src-a", "name")

    assert await store.last_analysis_result(SECTION, "src-a") is None


@pytest.mark.parametrize("filters,kept", [((None, None), True), ((["test_*"], None), False), ((None, "high"), False)])
async def test_a_narrowed_request_is_not_kept_as_the_whole(redis, filters, kept):
    await store.remember_unfiltered(AnalysisSection.SECURITY_FINDINGS, "src-a", {"findings": []}, *filters)

    assert (await store.last_analysis_result(AnalysisSection.SECURITY_FINDINGS, "src-a") is not None) is kept


@pytest.mark.parametrize(
    "result,keep,kept",
    [
        ({"status": "success"}, True, True),
        ({"status": "error", "message": "nothing scanned"}, True, False),
        ({"status": "no_data"}, True, False),
        ({"status": "success"}, False, False),
    ],
)
async def test_a_task_keeps_only_a_finished_whole_answer(redis, result, keep, kept):
    async def work():
        return result

    assert await _kept(SECTION, "src-a", work(), lambda _answer: keep) is result
    assert (await store.last_analysis_result(SECTION, "src-a") is not None) is kept


_WRITERS = {"remember_result", "remember_unfiltered", "_kept"}


def _sections_written(backend: Path) -> set[str]:
    """The section names passed to a writing call anywhere in the product code."""
    written: set[str] = set()
    for path in backend.rglob("*.py"):
        if is_test_filename(path.name, include_js=False, include_conftest=False) or "AnalysisSection." not in (
            text := path.read_text(encoding="utf-8")
        ):
            continue
        for call in (node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Call)):
            if getattr(call.func, "id", None) in _WRITERS and call.args:
                written.add(getattr(call.args[0], "attr", ""))
    return written


def test_every_section_has_a_writer():
    written = _sections_written(Path(__file__).resolve().parents[1])

    assert {section.name for section in AnalysisSection} - written == set()


SECRET = "v" + "7q" * 4


async def _kept_text(payload: dict) -> str:
    await store.remember_result(SECTION, "src-a", payload)
    return json.dumps((await store.last_analysis_result(SECTION, "src-a")).result)


async def test_a_recommendation_for_a_credential_variable_loses_its_default(redis):
    rec = {"env_var_name": "AUTOBOT_DB_PASS", "default_value": SECRET}

    assert SECRET not in await _kept_text({"recommendations": [rec]})


async def test_an_unnamed_value_masked_in_its_own_quote_is_masked_everywhere(redis):
    line = f'SECRET_KEY = "{SECRET}"'
    finding = {"variable_name": None, "value": SECRET, "context": line, "current_usage": line}
    rec = {"env_var_name": "AUTOBOT_CONFIG_STRING", "default_value": SECRET}

    assert SECRET not in await _kept_text({"hardcoded_values": [finding], "recommendations": [rec]})


@pytest.mark.parametrize("name", ["SECRET_KEY", "PWD", "DB_PASS"])
async def test_quoted_code_loses_the_literal_of_a_credential_name(redis, name):
    assert SECRET not in await _kept_text({"findings": [{"current_code": f'{name} = "{SECRET}"'}]})


async def test_config_duplicates_lose_a_credential_value_in_list_and_report(redis):
    report = f"Report\n\nValue: '{SECRET}' (2 duplicates)\n     - a.py:1 (dataclass db_pass)"
    answer = {"duplicates": [{"value": SECRET, "locations": [{"file": "a.py", "line": 1}]}], "report": report}
    entry = {"value": SECRET, "sources": [{"context": "dataclass secret_key"}]}

    assert SECRET not in await _kept_text(answer)
    assert SECRET not in await _kept_text({"duplicates": [entry]})


@pytest.mark.parametrize("name", ["CACHE_KEY_PREFIX", "AUTHOR", "KEYBOARD_LAYOUT"])
async def test_a_name_that_only_resembles_a_credential_keeps_its_value(redis, name):
    report = f"Report\n\nValue: '{SECRET}' (2 duplicates)\n     - a.py:1 (dataclass {name.lower()})"
    payload = {
        "recommendations": [{"env_var_name": name, "default_value": SECRET}],
        "findings": [{"current_code": f'{name} = "{SECRET}"'}],
        "report": report,
    }

    assert (await _kept_text(payload)).count(SECRET) == 3


async def test_a_store_that_hangs_is_given_up(redis, monkeypatch):
    async def hang(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(redis, "set", hang)
    monkeypatch.setattr(store, "LAST_RESULT_WRITE_TIMEOUT_SECONDS", 0.05)

    await asyncio.wait_for(store.remember_result(SECTION, "src-a", {"n": 1}), timeout=5)


async def test_cancelling_the_caller_still_cancels_a_hanging_write(redis, monkeypatch):
    started = []

    async def hang(*_args, **_kwargs):
        started.append(True)
        await asyncio.Event().wait()

    monkeypatch.setattr(redis, "set", hang)
    task = asyncio.create_task(store.remember_result(SECTION, "src-a", {"n": 1}))
    await eventually(lambda: started, watch=task)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize(
    "registry,kept",
    [
        ({"return_value": None}, False),
        ({"return_value": object()}, True),
        ({"side_effect": ConnectionError("down")}, True),
    ],
)
async def test_a_removed_source_gets_nothing_and_an_unread_registry_writes(redis, monkeypatch, registry, kept):
    monkeypatch.setattr(source_scope, "_source_readers", lambda: (AsyncMock(**registry), AsyncMock()))

    await store.remember_result(SECTION, "src-a", {"n": 1})

    assert (await store.last_analysis_result(SECTION, "src-a") is not None) is kept


async def _health_score(monkeypatch):
    monkeypatch.setattr(analytics_quality, "_resolve_source_root_or_404", AsyncMock(return_value="/src"))
    monkeypatch.setattr(analytics_quality, "get_quality_data_from_storage", AsyncMock(return_value=None))
    return await analytics_quality.get_health_score(source_id="src-a", admin_check=True)


async def _pattern_result(monkeypatch):
    response = await last_results.get_last_analysis_result(AnalysisSection.PATTERN_SUMMARY, "src-a")
    body = json.loads(response.body)
    return {**(body["result"] or {}), "status": body["status"]}


#: Each section the page reads outside its generic read, with the route it reads it from.
_OWN_ROUTES = {
    "dependencies": lambda _: dependencies.get_cached_dependency_result(source_id="src-a"),
    "import_tree": lambda _: import_tree.get_cached_import_tree_result(source_id="src-a"),
    "duplicates": lambda _: duplicates.get_cached_duplicate_result(source_id="src-a"),
    "security_score": lambda _: code_intelligence.get_cached_security_score(source_id="src-a"),
    "bug_prediction": lambda _: analytics_bug_prediction.get_cached_bug_prediction(source_id="src-a"),
    "pattern_summary": _pattern_result,
    "quality_score": _health_score,
}


def test_every_section_read_elsewhere_has_its_route_tried_here():
    frontend = Path(__file__).parents[2] / "autobot-frontend/src/composables/analytics/useCodebaseLastResults.ts"
    block = frontend.read_text(encoding="utf-8").split("READ_ELSEWHERE = {")[1].split("}")[0]

    assert set(re.findall(r"^\s+(\w+):", block, re.MULTILINE)) == set(_OWN_ROUTES)


@pytest.mark.parametrize("name", sorted(_OWN_ROUTES))
async def test_the_route_of_a_section_serves_its_kept_result(redis, monkeypatch, name):
    await store.remember_result(AnalysisSection(name), "src-a", {"status": "success", "kept_mark": 7})
    _latest_task(monkeypatch, None)  # the task pointer has expired

    answer = await _OWN_ROUTES[name](monkeypatch)

    assert (answer["status"], answer["kept_mark"]) == ("success", 7)


@pytest.mark.parametrize(
    "task,latest_run",
    [
        (None, None),
        ({"status": "failed", "error": "boom", "completed_at": None}, "failed"),
        ({"status": "running", "task_id": "task-1"}, "running"),
    ],
)
async def test_the_kept_bug_prediction_is_read_whatever_the_latest_run_does(redis, monkeypatch, task, latest_run):
    await store.remember_result(AnalysisSection.BUG_PREDICTION, "src-a", {"total_files": 3})
    _latest_task(monkeypatch, task)

    answer = await analytics_bug_prediction.get_cached_bug_prediction(source_id="src-a")

    assert (answer["total_files"], answer.get("latest_run")) == (3, latest_run)


@pytest.mark.parametrize("task", [None, {"status": "failed", "error": "boom", "completed_at": None}])
async def test_a_result_too_large_to_keep_says_why_nothing_is_shown(redis, monkeypatch, task):
    monkeypatch.setattr(store, "LAST_RESULT_MAX_BYTES", 1)
    await store.remember_result(SECTION, "src-a", {"modules": 3})
    _latest_task(monkeypatch, task)

    answer = await cached_task_result("dep_task:", "src-a", SECTION)

    assert (answer["status"], answer["reason"]) == ("no_data", "too_large")


async def test_an_unreadable_kept_result_says_so(redis, monkeypatch):
    monkeypatch.setattr(redis, "get", AsyncMock(side_effect=ConnectionError("down")))
    _latest_task(monkeypatch, None)

    assert await cached_task_result("dep_task:", "src-a", SECTION) == {"status": "no_data", "reason": "unreadable"}


async def test_a_first_run_still_going_is_named_so_it_can_be_followed(redis, monkeypatch):
    _latest_task(monkeypatch, {"status": "running", "task_id": "task-1"})

    answer = await cached_task_result("dep_task:", "src-a", SECTION)

    assert answer == {"status": "no_data", "latest_run": "running", "latest_task_id": "task-1"}


def _pattern_run(monkeypatch, root, scanned, checkpoint, **request):
    """Run the pattern task on *scanned* of a source at *root*; the keeping call is what is asked about."""
    keep = AsyncMock()
    analyzer = MagicMock()
    analyzer.return_value.analyze_directory = AsyncMock(return_value=MagicMock(to_dict=lambda: {"report": 1}))
    analyzer.return_value._store_patterns = AsyncMock()
    monkeypatch.setattr("code_intelligence.pattern_analysis.CodePatternAnalyzer", analyzer)
    monkeypatch.setattr(analytics_tasks, "remember_result", keep)
    monkeypatch.setattr(analytics_tasks, "_progress", lambda *a, **k: None)
    monkeypatch.setattr(analytics_tasks, "_confirmed_dir_or_refusal", AsyncMock(return_value=(scanned, None)))
    monkeypatch.setattr(analytics_tasks, "_scan_root_or_refusal", AsyncMock(return_value=(root, None)))
    monkeypatch.setattr(analytics_tasks, "load_path_checkpoint", AsyncMock(return_value=checkpoint))
    monkeypatch.setattr(analytics_tasks, "save_path_checkpoint", AsyncMock())
    body = {"source_id": "src-a", "path": scanned, **request}
    assert analytics_tasks.run_pattern_analysis.apply(args=(body,)).failed() is False
    return keep


@pytest.mark.parametrize("sub_path,enabled,whole", [("", True, True), ("pkg", True, False), ("", False, False)])
def test_only_a_whole_pattern_run_is_kept(tmp_path, monkeypatch, sub_path, enabled, whole):
    (tmp_path / "pkg").mkdir()
    scanned = str(tmp_path / sub_path) if sub_path else str(tmp_path)

    keep = _pattern_run(monkeypatch, tmp_path, scanned, None, enable_regex_detection=enabled)

    assert keep.await_count == (1 if whole else 0)
    if whole:
        assert keep.await_args.args[0] is AnalysisSection.PATTERN_SUMMARY


def test_a_run_answered_from_its_checkpoint_keeps_nothing(tmp_path, monkeypatch):
    keep = _pattern_run(monkeypatch, tmp_path, str(tmp_path), {"report": 1})

    keep.assert_not_awaited()
