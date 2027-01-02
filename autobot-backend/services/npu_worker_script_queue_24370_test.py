# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The older NPU worker script loses no queued task and publishes one outcome for each (#24370)."""

import asyncio
import importlib.util
import json
import logging
from unittest.mock import AsyncMock

import fakeredis
import pytest
from fastapi.testclient import TestClient

from autobot_shared.paths import project_root
from autobot_shared.redis_management.config import SOCKET_TIMEOUT_S

_SCRIPT = project_root() / "autobot-infrastructure" / "shared" / "scripts" / "utilities" / "npu_worker.py"
_PENDING, _PROCESSING = "npu_tasks_pending", "npu_tasks_processing"
_COMPLETED, _FAILED = "npu_tasks_completed", "npu_tasks_failed"
_TASK = json.dumps({"task_id": "t1", "task_type": "text_classification", "model_name": "m", "input_data": {}}).encode()


def _script():
    spec = importlib.util.spec_from_file_location("npu_worker_script_24370", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _worker(redis_client):
    worker = _script().NPUWorker()
    worker.redis_client = redis_client
    return worker


def _redis():
    return fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer())  # bytes, as the script asks for


async def _queues(redis) -> dict[str, list[bytes]]:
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


class _CannotPublish:
    """The connection fails at the publishing script, before it ran."""

    def __init__(self, redis):
        self.redis = redis

    def __getattr__(self, name):
        return getattr(self.redis, name)

    async def eval(self, *_args):
        raise ConnectionError("lost")


class _RepeatsThePublish:
    """The reply of the publishing script is lost once, and the client sends it again."""

    def __init__(self, redis):
        self.redis, self.replies = redis, []

    def __getattr__(self, name):
        return getattr(self.redis, name)

    async def eval(self, *args):
        self.replies.append(await self.redis.eval(*args))
        self.replies.append(await self.redis.eval(*args))
        return self.replies[-1]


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


@pytest.mark.parametrize(
    "unreadable",
    [b"not json", b"[1]", b'{"task_id": "\xff"}', b"[" * 100_000],
    ids=["no-json", "no-object", "no-utf-8", "nested-too-deeply"],
)
async def test_a_task_that_cannot_be_parsed_is_published_as_failed_and_counted(unreadable):
    redis = _redis()
    await redis.rpush(_PENDING, unreadable)
    worker = _worker(redis)

    await worker.take_next_task()

    queues = await _queues(redis)
    (failed,) = [json.loads(entry) for entry in queues[_FAILED]]
    assert (failed["status"], failed["raw_task"]) == ("failed", unreadable.decode(errors="backslashreplace"))
    assert (queues[_PENDING], queues[_PROCESSING], queues[_COMPLETED], worker.failed_count) == ([], [], [], 1)


async def test_a_publish_that_fails_publishes_nothing_and_keeps_the_task(caplog):
    redis = _redis()
    await redis.rpush(_PENDING, _TASK)
    worker = _worker(_CannotPublish(redis))

    with pytest.raises(ConnectionError):
        await worker.take_next_task()

    queues = await _queues(redis)
    assert (queues[_COMPLETED], queues[_FAILED], worker.failed_count) == ([], [], 0)
    assert queues[_PROCESSING] == [_TASK]
    assert "Task t1: outcome not published" in caplog.text


@pytest.mark.parametrize(("entry", "queue"), [(_TASK, _COMPLETED), (b"not json", _FAILED)])
async def test_a_publish_the_client_repeats_gives_one_outcome(entry, queue):
    redis = _redis()
    await redis.rpush(_PENDING, entry)
    client = _RepeatsThePublish(redis)

    await _worker(client).take_next_task()

    queues = await _queues(redis)
    assert client.replies == [1, 0]
    assert len(queues[queue]) == 1
    assert len(queues[_COMPLETED]) + len(queues[_FAILED]) == 1
    assert queues[_PROCESSING] == []


async def test_the_client_is_asked_for_bytes(monkeypatch):
    module = _script()
    asked: dict = {}

    async def _client(**kwargs):
        asked.update(kwargs)

    monkeypatch.setattr(module, "get_async_redis_client", _client)
    worker = module.NPUWorker()
    worker.initialize_npu = AsyncMock()

    await worker.initialize()

    assert asked == {"database": "main", "decode_responses": False}


async def test_the_take_blocks_for_less_than_the_socket_timeout():
    redis = AsyncMock()
    redis.blmove.return_value = None

    await _worker(redis).take_next_task()

    assert redis.blmove.await_args.args[2] < SOCKET_TIMEOUT_S


async def test_a_failed_answer_does_not_carry_the_exception_text(caplog):
    redis = _redis()
    await redis.rpush(_PENDING, _TASK)
    worker = _worker(redis)
    worker.process_task = AsyncMock(side_effect=ValueError("private detail"))

    await worker.take_next_task()

    (failed,) = (await _queues(redis))[_FAILED]
    assert b"private detail" not in failed
    assert json.loads(failed)["error"] == "Task processing failed (ValueError)"
    assert "private detail" in caplog.text
    request = {"task_type": "text_classification", "model_name": "m", "input_data": {}}
    answer = TestClient(worker.app).post("/inference", json=request).json()
    assert answer["error"] == "Task processing failed (ValueError)"


async def test_tasks_left_by_an_earlier_run_are_reported_and_stay_where_they_are(caplog):
    redis = _redis()
    await redis.rpush(_PROCESSING, _TASK)
    worker = _worker(redis)

    with caplog.at_level(logging.WARNING):
        await worker._report_unfinished_tasks()

    assert f"1 task(s) in {_PROCESSING}" in caplog.text
    queues = await _queues(redis)
    assert (queues[_PROCESSING], queues[_PENDING]) == ([_TASK], [])
