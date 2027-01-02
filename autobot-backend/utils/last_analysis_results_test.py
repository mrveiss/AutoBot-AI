# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The last finished result of each analysis is kept and served (#20491)."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock

import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api.source_scope import cached_task_result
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

    assert await _kept(SECTION, "src-a", work(), keep) is result
    assert (await store.last_analysis_result(SECTION, "src-a") is not None) is kept


_WRITERS = {"remember_result", "remember_unfiltered", "_kept"}


def _sections_written(backend: Path) -> set[str]:
    """The section names passed to a writing call anywhere in the product code."""
    written: set[str] = set()
    for path in backend.rglob("*.py"):
        if path.name.endswith("_test.py") or "AnalysisSection." not in (text := path.read_text(encoding="utf-8")):
            continue
        for call in (node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Call)):
            if getattr(call.func, "id", None) in _WRITERS and call.args:
                written.add(getattr(call.args[0], "attr", ""))
    return written


def test_every_section_has_a_writer():
    written = _sections_written(Path(__file__).resolve().parents[1])

    assert {section.name for section in AnalysisSection} - written == set()
