# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The batch job routes keep their synchronous Redis calls off the event loop (#24525)."""

import json

import pytest
from fastapi import HTTPException

import api.batch_job_records as _records
import api.batch_jobs as _bj
from api.batch_jobs_schedules_test import _FakeRedis, _seed_schedule  # noqa: F401  (sets up the stubs first)
from api.schemas_workflows import BatchScheduleUpdate
from testkit.thread_recorder import ThreadRecorder

_ADMIN = {"user_id": "root", "role": "admin"}


class _Page:
    offset, limit = 0, 50


@pytest.fixture()
def redis(monkeypatch):
    recorder = ThreadRecorder(_FakeRedis())
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: recorder)
    return recorder


async def _template(name: str):
    return await _bj.create_batch_template(name, _bj.BatchJobType.backup, {}, current_user=_ADMIN)


@pytest.mark.asyncio
async def test_template_routes_call_redis_off_the_loop(redis):
    created = await _template("a")
    await _bj.get_batch_template(created.template_id, current_user=_ADMIN)
    await _bj.list_batch_templates(current_user=_ADMIN)
    await _bj.delete_batch_template(created.template_id, current_user=_ADMIN)

    assert redis.calls
    assert redis.on_this_thread() == []


@pytest.mark.asyncio
async def test_job_routes_call_redis_off_the_loop(redis):
    job_data = _bj.BatchJobCreate(name="j", job_type=_bj.BatchJobType.backup, parameters={})
    job = await _bj.create_batch_job(job_data, current_user=_ADMIN)
    await _bj.get_batch_job(job.job_id, current_user=_ADMIN)
    await _bj.list_batch_jobs(status=None, job_type=None, pagination=_Page(), current_user=_ADMIN)
    await _bj.delete_batch_job(job.job_id, current_user=_ADMIN)

    assert redis.calls
    assert redis.on_this_thread() == []


@pytest.mark.asyncio
async def test_a_list_reads_all_records_with_one_command(redis):
    await _template("a")
    await _template("b")
    redis.calls.clear()

    assert len(await _bj.list_batch_templates(current_user=_ADMIN)) == 2
    assert redis.names().count("mget") == 1
    assert "get" not in redis.names()


def _schedule_written_by_another(monkeypatch, write):
    """A stored schedule that *write* changes once, right after the update has read it under WATCH."""
    stored = _FakeRedis()
    _seed_schedule(stored, schedule_id="s1")
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: stored)
    real_replace = _records.replace_schedule

    def _replace(client, schedule_id, change):
        pending = [write]

        def _change_after_the_other_writer(schedule):
            if pending:
                pending.pop()(stored, _bj._get_schedule_key(schedule_id))
            change(schedule)

        return real_replace(client, schedule_id, _change_after_the_other_writer)

    monkeypatch.setattr(_records, "replace_schedule", _replace)
    return stored


@pytest.mark.asyncio
async def test_a_schedule_deleted_during_an_update_stays_deleted(monkeypatch):
    stored = _schedule_written_by_another(monkeypatch, lambda store, key: store.delete(key))

    with pytest.raises(HTTPException) as refused:
        await _bj.update_batch_schedule("s1", BatchScheduleUpdate(enabled=False), current_user=_ADMIN)

    assert refused.value.status_code == 404
    assert stored.get(_bj._get_schedule_key("s1")) is None


@pytest.mark.asyncio
async def test_a_change_made_during_an_update_is_kept(monkeypatch):
    def _other_writer(store, key):
        record = json.loads(store.get(key))
        store.set(key, json.dumps({**record, "job_id": "job-2"}))

    stored = _schedule_written_by_another(monkeypatch, _other_writer)

    await _bj.update_batch_schedule("s1", BatchScheduleUpdate(enabled=False), current_user=_ADMIN)

    saved = json.loads(stored.get(_bj._get_schedule_key("s1")))
    assert saved["job_id"] == "job-2" and saved["enabled"] is False
