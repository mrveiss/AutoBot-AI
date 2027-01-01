# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The batch job routes keep their synchronous Redis calls off the event loop (#24525)."""

import pytest

import api.batch_jobs as _bj
from api.batch_jobs_schedules_test import _FakeRedis  # noqa: F401  (sets up the stubs first)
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
