# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18751: POST /api/batch-jobs/{job_id}/cancel is non-destructive and stops further processing."""

import json

import pytest
from fastapi import HTTPException

import api.batch_jobs as _bj  # noqa: E402
from api.batch_jobs_run_route_test import _seed_job  # noqa: E402
from api.batch_jobs_schedules_test import _FakeRedis  # noqa: E402
from api.schemas_workflows import BatchJobStatus  # noqa: E402

_USER = {"user_id": "test"}


class _LogRedis(_FakeRedis):
    """_FakeRedis whose log list is real, so a cancel's log entry can be read back."""

    def __init__(self):
        super().__init__()
        self._lists: dict[str, list] = {}

    def rpush(self, key, *values):
        self._lists.setdefault(key, []).extend(values)
        return len(self._lists[key])

    def lrange(self, key, start, end):
        return list(self._lists.get(key, []))


def _stored_status(redis, job_id):
    return json.loads(redis.get(_bj._get_job_key(job_id)))["status"]


@pytest.mark.asyncio
async def test_cancel_marks_cancelled_and_keeps_job_and_logs(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    redis.rpush(_bj._get_logs_key("job-1"), '{"timestamp": "2026-01-01T00:00:00Z", "level": "info", "message": "x"}')
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    result = await _bj.cancel_batch_job("job-1", current_user=_USER)

    assert result.status == BatchJobStatus.cancelled
    assert _stored_status(redis, "job-1") == "cancelled"  # the record is kept, not deleted
    assert "job-1" in redis.smembers("batch:jobs:all")  # still indexed
    assert redis.hget(_bj.ownership.owners_key(_bj.ownership.JOBS), "job-1") is not None  # owner kept
    logs = await _bj.get_job_logs("job-1", current_user=_USER)
    assert len(logs) == 2 and logs[-1].message == "Job job-1 cancelled"  # old log kept, cancel logged


@pytest.mark.asyncio
async def test_cancel_404_for_unknown_job(monkeypatch):
    redis = _LogRedis()
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    with pytest.raises(HTTPException) as exc_info:
        await _bj.cancel_batch_job("does-not-exist", current_user=_USER)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_cancel_leaves_finished_job_unchanged(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.completed)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    result = await _bj.cancel_batch_job("job-1", current_user=_USER)

    assert result.status == BatchJobStatus.completed
    assert _stored_status(redis, "job-1") == "completed"


def test_executor_does_not_start_a_cancelled_job(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.cancelled)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)
    monkeypatch.setattr(bjt, "_execute_batch_job", lambda job: pytest.fail("a cancelled job must not execute"))

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"


def test_executor_keeps_cancelled_when_cancelled_mid_run(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    def _cancel_during_run(job):
        _bj.cancel_job(redis, _bj._deserialize_job(redis.get(_bj._get_job_key("job-1"))))
        return {"done": True}

    monkeypatch.setattr(bjt, "_execute_batch_job", _cancel_during_run)

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"


def test_executor_keeps_cancelled_when_cancelled_during_a_failing_run(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    def _cancel_then_fail(job):
        _bj.cancel_job(redis, _bj._deserialize_job(redis.get(_bj._get_job_key("job-1"))))
        raise RuntimeError("boom")

    monkeypatch.setattr(bjt, "_execute_batch_job", _cancel_then_fail)

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"  # not overwritten with failed
