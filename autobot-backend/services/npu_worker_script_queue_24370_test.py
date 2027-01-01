# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The older NPU worker script loses no queued task and publishes one outcome for each (#24370)."""

import asyncio
import importlib.util
import json
import logging

import fakeredis
import pytest

from autobot_shared.paths import project_root

_SCRIPT = project_root() / "autobot-infrastructure" / "shared" / "scripts" / "utilities" / "npu_worker.py"
_PENDING, _PROCESSING = "npu_tasks_pending", "npu_tasks_processing"
_COMPLETED, _FAILED = "npu_tasks_completed", "npu_tasks_failed"
_TASK = json.dumps({"task_id": "t1", "task_type": "text_classification", "model_name": "m", "input_data": {}})


def _worker(redis_client):
    spec = importlib.util.spec_from_file_location("npu_worker_script_24370", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    worker = module.NPUWorker()
    worker.redis_client = redis_client
    return worker


def _redis():
    return fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)


async def _queues(redis) -> dict[str, list[str]]:
    return {name: await redis.lrange(name, 0, -1) for name in (_PENDING, _PROCESSING, _COMPLETED, _FAILED)}


class _StopsAfterTheTake:
    """The process stops at the first command after it took a task."""

    def __init__(self, redis):
        self.redis, self.taken = redis, False

    def __getattr__(self, name):
        if self.taken:
            raise asyncio.CancelledError
        command = getattr(self.redis, name)
        if name not in ("blpop", "blmove"):
            return command

        async def _take(*args, **kwargs):
            result = await command(*args, **kwargs)
            self.taken = True
            return result

        return _take


class _CannotRemove:
    """The connection fails wherever the processing entry is removed."""

    def __init__(self, redis):
        self.redis = redis

    def __getattr__(self, name):
        return getattr(self.redis, name)

    async def lrem(self, *_args):
        raise ConnectionError("lost")

    def pipeline(self, **kwargs):
        pipe = self.redis.pipeline(**kwargs)

        async def _lost():
            raise ConnectionError("lost")

        pipe.execute = _lost
        return pipe


async def test_a_stop_right_after_the_take_loses_no_task():
    redis = _redis()
    await redis.rpush(_PENDING, _TASK)

    with pytest.raises(asyncio.CancelledError):
        await _worker(_StopsAfterTheTake(redis)).task_processing_loop()

    queues = await _queues(redis)
    assert queues[_PENDING] + queues[_PROCESSING] == [_TASK]


async def test_a_completed_task_has_one_outcome_and_leaves_the_processing_queue():
    redis = _redis()
    await redis.rpush(_PENDING, _TASK)
    worker = _worker(redis)

    await worker.take_next_task()

    queues = await _queues(redis)
    assert [json.loads(entry)["status"] for entry in queues[_COMPLETED]] == ["completed"]
    assert (queues[_PENDING], queues[_PROCESSING], queues[_FAILED], worker.failed_count) == ([], [], [], 0)


@pytest.mark.parametrize("unreadable", ["not json", "[1]"])
async def test_a_task_that_cannot_be_parsed_is_published_as_failed_and_counted(unreadable):
    redis = _redis()
    await redis.rpush(_PENDING, unreadable)
    worker = _worker(redis)

    await worker.take_next_task()

    queues = await _queues(redis)
    (failed,) = [json.loads(entry) for entry in queues[_FAILED]]
    assert (failed["status"], failed["raw_task"]) == ("failed", unreadable)
    assert (queues[_PENDING], queues[_PROCESSING], queues[_COMPLETED], worker.failed_count) == ([], [], [], 1)


async def test_a_removal_that_fails_publishes_no_second_outcome():
    redis = _redis()
    await redis.rpush(_PENDING, _TASK)
    worker = _worker(_CannotRemove(redis))

    with pytest.raises(ConnectionError):
        await worker.take_next_task()

    queues = await _queues(redis)
    assert len(queues[_COMPLETED]) + len(queues[_FAILED]) <= 1
    assert (queues[_FAILED], worker.failed_count) == ([], 0)
    assert queues[_PROCESSING] == [_TASK]


async def test_tasks_left_by_an_earlier_run_are_reported_and_stay_where_they_are(caplog):
    redis = _redis()
    await redis.rpush(_PROCESSING, _TASK)
    worker = _worker(redis)

    with caplog.at_level(logging.WARNING):
        await worker._report_unfinished_tasks()

    assert f"1 task(s) in {_PROCESSING}" in caplog.text
    queues = await _queues(redis)
    assert (queues[_PROCESSING], queues[_PENDING]) == ([_TASK], [])
