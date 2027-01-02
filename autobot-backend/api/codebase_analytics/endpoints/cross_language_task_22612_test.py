# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-language analysis is a task, not a request (#22612).

Redis is one fake shared by everything, as the server is shared by the API workers and the Celery
worker: nothing below passes a run from one step to the next through process memory.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest
from fastapi import HTTPException

from api.codebase_analytics.endpoints import cross_language_patterns as clp
from autobot_shared.coordination import work_claims
from testkit.redis_standin import hand_out
from utils import cross_language_runs as runs

_RAW_CAUSE = "boom /srv/private/tree"


@pytest.fixture
def redis(monkeypatch):
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)
    hand_out(monkeypatch, fake)  # the function-level imports (latest_task_id helpers)
    hand_out(monkeypatch, fake, runs)
    hand_out(monkeypatch, fake, work_claims)  # the claim registry behind the one-run guard
    return fake


@pytest.fixture
def celery_states(monkeypatch):
    """What the result backend says per task id; an id it never heard of is PENDING, as in Celery."""
    states: dict = {}

    def _result(task_id, app=None):
        state, info = states.get(task_id, ("PENDING", None))
        return SimpleNamespace(id=task_id, state=state, info=info)

    monkeypatch.setattr("utils.celery_task_status.AsyncResult", _result)
    return states


@pytest.fixture
def enqueued(monkeypatch, tmp_path):
    """The POST route with a resolvable source; records what reached the broker."""
    sent = MagicMock()
    monkeypatch.setattr(clp, "resolve_scan_root", AsyncMock(return_value=tmp_path))
    monkeypatch.setattr(clp.run_cross_language_analysis_task, "apply_async", sent)
    return sent


async def _start(source_id="A") -> dict:
    return json.loads((await clp.run_cross_language_analysis(source_id=source_id)).body)


async def _status(task_id, source_id="A") -> dict:
    return json.loads((await clp.get_cross_language_status(task_id, source_id=source_id)).body)


async def test_post_returns_the_task_without_running_the_detector(redis, celery_states, enqueued, monkeypatch):
    detector = MagicMock()
    monkeypatch.setattr("code_intelligence.cross_language_patterns.CrossLanguagePatternDetector", detector)

    body = await _start()

    assert body["status"] == "running" and body["task_id"] and body["already_running"] is False
    enqueued.assert_called_once_with(args=["A", True, True], task_id=body["task_id"], expires=runs.QUEUE_SECONDS)
    detector.assert_not_called()
    assert await _status(body["task_id"]) == {"task_id": body["task_id"], "status": "running", "stage": "queued"}
    celery_states[body["task_id"]] = ("STARTED", {})
    assert (await _status(body["task_id"]))["stage"] == "analyzing"


async def test_a_second_post_returns_the_running_task(redis, celery_states, enqueued):
    first, second = await _start(), await _start()

    assert second["task_id"] == first["task_id"] and second["already_running"] is True
    assert enqueued.call_count == 1
    assert (await _start("B"))["task_id"] != first["task_id"], "another source is not blocked"


async def test_a_dead_process_frees_the_source_and_reads_as_unknown(redis, celery_states, enqueued):
    first = await _start()
    celery_states[first["task_id"]] = ("STARTED", {})  # the backend keeps saying this for ever
    await redis.delete(*await redis.keys("*cross-language.A|*"))  # the claim expired: nothing renewed it

    assert (await _status(first["task_id"]))["status"] == "unknown"
    assert (await _start())["task_id"] != first["task_id"]


async def test_a_refused_enqueue_releases_the_source(redis, celery_states, enqueued):
    enqueued.side_effect = OSError(_RAW_CAUSE)
    with pytest.raises(HTTPException) as refused:
        await _start()

    assert refused.value.status_code == 503 and _RAW_CAUSE not in str(refused.value.detail)
    assert await runs.analysis_holder("A") is None


async def test_a_failure_says_a_fixed_sentence_only(redis, celery_states, enqueued):
    task_id = (await _start())["task_id"]
    celery_states[task_id] = ("FAILURE", RuntimeError(_RAW_CAUSE))

    body = await _status(task_id)
    assert body == {"task_id": task_id, "status": "failed", "error": runs.FAILED_MESSAGE, "reason": None}


async def test_a_timed_out_run_says_so(redis, celery_states, enqueued):
    task_id = (await _start())["task_id"]
    celery_states[task_id] = ("SUCCESS", {"status": "error", "message": runs.TIMED_OUT_MESSAGE})

    assert (await _status(task_id))["reason"] == "timeout"


async def test_another_source_cannot_read_a_task(redis, celery_states, enqueued):
    task_id = (await _start("A"))["task_id"]
    celery_states[task_id] = ("SUCCESS", {"result": {"owner": "A"}})
    await runs.publish_result("A", task_id)

    assert await _status(task_id, "B") == {"task_id": task_id, "status": "unknown"}
    assert await _status(task_id, "A") == {"task_id": task_id, "status": "completed"}, "the panel reads no result here"
    assert (await _status("never-existed"))["status"] == "unknown"


@pytest.mark.parametrize("final", ["SUCCESS", "FAILURE", "REVOKED"])
async def test_a_claim_left_by_an_ended_task_is_taken_over(redis, celery_states, enqueued, final):
    first = await _start()
    celery_states[first["task_id"]] = (final, {})  # ended, and nothing released the claim
    if final == "SUCCESS":
        await runs.note_run_outcome("A", True)

    second = await _start()

    assert second["task_id"] != first["task_id"] and second["already_running"] is False


async def test_a_cancelled_request_gives_the_claim_back(redis, celery_states, enqueued):
    enqueued.side_effect = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await _start()

    assert await runs.analysis_holder("A") is None


async def test_a_finished_run_without_a_published_result_is_not_completed(redis, celery_states, enqueued):
    task_id = (await _start())["task_id"]
    celery_states[task_id] = ("SUCCESS", {"result": {}})

    assert (await _status(task_id))["status"] == "running", "still publishing while it holds the claim"
    await runs.release_analysis("A", task_id)
    assert (await _status(task_id))["status"] == "failed"


def _stored_analysis() -> dict:
    """The parts of ``CrossLanguageAnalysis.to_dict()`` that the read routes used here take."""
    return {
        "analysis_id": "cla_1",
        "scan_timestamp": "2027-01-01T00:00:00+00:00",
        "files_analyzed": {"python": 1, "typescript": 1, "vue": 0, "total": 2},
        "statistics": dict.fromkeys(
            ("total_patterns", "critical_issues", "high_issues", "medium_issues", "low_issues"), 0
        ),
        "performance": {"analysis_time_ms": 1.0, "embeddings_generated": 0, "llm_calls": 0, "cache_hits": 0},
        "dto_mismatches": [{"type_name": "User"}],
        "validation_duplications": [],
        "api_contract_mismatches": [],
        "pattern_matches": [],
    }


async def test_a_published_result_is_read_by_the_routes_until_cleared(redis, celery_states, enqueued, monkeypatch):
    task_id = (await _start())["task_id"]
    running = json.loads((await clp.get_cross_language_summary(source_id="A")).body)
    assert running["status"] == "empty" and running["running_task_id"] == task_id
    celery_states[task_id] = ("SUCCESS", {"result": _stored_analysis()})
    await runs.publish_result("A", task_id)
    await runs.release_analysis("A", task_id)

    summary = json.loads((await clp.get_cross_language_summary(source_id="A")).body)
    section = json.loads((await clp.get_dto_mismatches(source_id="A")).body)
    assert summary["summary"]["analysis_id"] == "cla_1" and summary["running_task_id"] is None
    assert "User" in json.dumps(section)
    assert (await runs.latest_analysis("B")) is None

    await clp.clear_cross_language_cache(source_id="A")
    assert await runs.latest_analysis("A") is None


def test_the_summary_of_a_stored_result_carries_its_own_fields():
    summary = clp._summary_of(_stored_analysis())

    assert summary["analysis_id"] == "cla_1" and summary["files_analyzed"]["total"] == 2


def test_the_summary_names_the_gaps_and_reads_an_earlier_result_without_them():
    earlier = {key: value for key, value in _stored_analysis().items() if key != "incomplete"}

    assert clp._summary_of(earlier)["incomplete"] == []
    assert clp._summary_of({**earlier, "incomplete": ["gap"]})["incomplete"] == ["gap"]


async def test_a_successful_task_that_is_still_publishing_keeps_the_source(redis, celery_states, enqueued):
    first = await _start()
    celery_states[first["task_id"]] = ("SUCCESS", {"result": {}})  # no mark, no outcome yet

    assert (await _start())["task_id"] == first["task_id"]


@pytest.mark.parametrize("state, short", [("PENDING", False), ("STARTED", True)])
async def test_only_a_task_that_has_not_started_gets_the_queue_time(redis, celery_states, enqueued, state, short):
    task_id = "t-queued"
    await work_claims.try_acquire(
        runs._scope("A"), agent_id=runs._CLAIM_AGENT, task_id=task_id, intent="test", ttl_s=runs.LEASE_SECONDS
    )
    celery_states[task_id] = (state, {})

    await runs.keep_queued("A", task_id)

    (key,) = await redis.keys("*cross-language.A|*")
    assert (await redis.ttl(key) <= runs.LEASE_SECONDS) is short


async def test_the_last_run_is_told_per_source(redis, celery_states, enqueued):
    await runs.note_run_outcome("A", False)

    assert await runs.last_run_problem("A") == "failed"
    assert await runs.last_run_problem("B") is None


async def test_a_run_that_noted_no_end_is_unfinished_once_its_claim_is_gone(redis, celery_states, enqueued):
    task_id = (await _start())["task_id"]
    assert await runs.last_run_problem("A") is None, "it is still queued or running"

    await runs.release_analysis("A", task_id)  # as when the claim of a killed run expires

    assert await runs.last_run_problem("A") == "unfinished"


_READ_ROUTES = (
    "get_cross_language_summary",
    "get_dto_mismatches",
    "get_validation_duplications",
    "get_api_contract_mismatches",
    "get_semantic_matches",
    "get_patterns_by_category",
)


@pytest.mark.parametrize("route", _READ_ROUTES)
async def test_an_unreadable_store_is_a_503_not_no_analysis(redis, monkeypatch, route):
    read = getattr(clp, route)
    assert (await read(source_id="A")).status_code in (200, 400)  # readable and empty
    monkeypatch.setattr(runs, "read_latest_task_result", AsyncMock(side_effect=RuntimeError(_RAW_CAUSE)))

    with pytest.raises(HTTPException) as refused:
        await read(source_id="A")

    assert refused.value.status_code == 503 and _RAW_CAUSE not in str(refused.value.detail)


async def test_a_summary_without_the_claim_registry_is_a_503(redis, monkeypatch):
    monkeypatch.setattr(runs, "list_claims", AsyncMock(side_effect=RuntimeError(_RAW_CAUSE)))

    with pytest.raises(HTTPException) as refused:
        await clp.get_cross_language_summary(source_id="A")

    assert refused.value.status_code == 503


async def _summary(source_id="A") -> dict:
    return json.loads((await clp.get_cross_language_summary(source_id=source_id)).body)


@pytest.mark.parametrize("stored", [False, True])
async def test_the_summary_says_how_the_last_run_ended(redis, celery_states, enqueued, stored):
    if stored:
        celery_states["t-old"] = ("SUCCESS", {"result": _stored_analysis()})
        await runs.publish_result("A", "t-old")
    task_id = (await _start())["task_id"]
    assert (await _summary())["last_run_problem"] is None, "a run is going"

    await runs.release_analysis("A", task_id)  # as when the claim of a killed run expires
    body = await _summary()
    assert body["last_run_problem"] == "unfinished" and body["has_cached_data"] is stored
    await runs.note_run_outcome("A", False)
    assert (await _summary())["last_run_problem"] == "failed"
    await runs.note_run_outcome("A", True)
    assert (await _summary())["last_run_problem"] is None


@pytest.mark.parametrize("broken", ["get", "result backend"])
async def test_a_status_that_cannot_be_read_is_a_503(redis, celery_states, enqueued, monkeypatch, broken):
    task_id = (await _start())["task_id"]
    failing = MagicMock(side_effect=ConnectionError(_RAW_CAUSE))
    if broken == "get":
        monkeypatch.setattr(redis, "get", failing)
    else:
        monkeypatch.setattr("utils.celery_task_status.AsyncResult", failing)

    with pytest.raises(HTTPException) as refused:
        await _status(task_id)

    assert refused.value.status_code == 503 and _RAW_CAUSE not in str(refused.value.detail)


async def test_a_cache_that_cannot_be_cleared_is_a_503(redis, monkeypatch):
    monkeypatch.setattr(redis, "delete", MagicMock(side_effect=ConnectionError(_RAW_CAUSE)))

    with pytest.raises(HTTPException) as refused:
        await clp.clear_cross_language_cache(source_id="A")

    assert refused.value.status_code == 503 and _RAW_CAUSE not in str(refused.value.detail)


async def test_a_timed_out_run_is_still_named_after_a_reload(redis, celery_states, enqueued):
    task_id = (await _start())["task_id"]
    celery_states[task_id] = ("SUCCESS", {"status": "error", "message": runs.TIMED_OUT_MESSAGE})
    await runs.note_run_outcome("A", False, timed_out=True)

    assert (await _start())["task_id"] != task_id, "a run that timed out does not keep the source"
    await runs.note_run_outcome("A", False, timed_out=True)
    await runs.release_analysis("A", await runs.analysis_holder("A"))
    assert (await _summary())["last_run_problem"] == "timed_out"


async def test_the_lifetimes_follow_the_limits(redis, celery_states, enqueued, monkeypatch):
    monkeypatch.setattr(runs, "RESULT_SECONDS", 120)
    task_id = (await _start())["task_id"]
    longest_run = runs.QUEUE_SECONDS + runs.RUN_TIMEOUT_SECONDS
    assert await redis.ttl(runs._record_key(task_id)) > longest_run
    assert await redis.ttl(runs._outcome_key("A")) > longest_run, "a started run is not forgotten early"

    await runs.publish_result("A", task_id)
    await runs.note_run_outcome("A", True)

    (pointer,) = await redis.keys("*latest_task_id")
    assert await redis.ttl(pointer) <= 120 and await redis.ttl(runs._outcome_key("A")) <= 120
