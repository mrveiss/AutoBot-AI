# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-language analysis is a task, not a request (#22612).

Redis is one fake shared by everything, as the server is shared by the API workers and the Celery
worker: nothing below passes a run from one step to the next through process memory.
"""

from __future__ import annotations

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

    def _result(task_id):
        state, info = states.get(task_id, ("PENDING", None))
        return SimpleNamespace(id=task_id, state=state, info=info)

    monkeypatch.setattr(runs, "AsyncResult", _result)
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
    enqueued.assert_called_once_with(args=["A", True, True], task_id=body["task_id"])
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

    assert await _status(task_id, "B") == {"task_id": task_id, "status": "unknown"}
    assert (await _status(task_id, "A"))["result"] == {"owner": "A"}
    assert (await _status("never-existed"))["status"] == "unknown"
