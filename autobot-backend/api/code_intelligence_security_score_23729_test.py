# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A read of GET /security/score never queues a second scan (#23729)."""

from __future__ import annotations

import json
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import code_intelligence as mod
from utils import celery_task_status


class _Redis:
    """The analytics Redis: values, and the expiry each was stored with."""

    def __init__(self):
        self.values: dict = {}
        self.expiries: dict = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key], self.expiries[key] = value, ex


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Outside stores only: Redis, and Celery's queue and result backend."""
    redis, tasks, queued = _Redis(), {}, []

    def delay(*_args):
        task_id = f"scan-{len(queued) + 1}"
        queued.append(task_id)
        return SimpleNamespace(id=task_id)

    def result_of(task_id, app=None):
        state, info = tasks.get(task_id, ("PENDING", None))  # Celery: an unknown id is PENDING too
        return SimpleNamespace(id=task_id, state=state, info=info)

    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=redis))
    monkeypatch.setattr(celery_task_status, "AsyncResult", result_of)
    monkeypatch.setattr(mod.run_security_analysis, "delay", MagicMock(side_effect=delay))
    monkeypatch.setattr(mod, "resolve_scan_root", AsyncMock(return_value=tmp_path))
    return SimpleNamespace(redis=redis, tasks=tasks, queued=queued)


async def _read() -> dict:
    response = await mod.get_security_score(source_id="src-a", admin_check=True)
    return json.loads(response.body)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["PENDING", "STARTED", "PROGRESS"])
async def test_two_reads_while_a_scan_is_unfinished_queue_one_scan(world, state):
    first = await _read()
    world.tasks["scan-1"] = (state, None)
    second = await _read()

    assert world.queued == ["scan-1"]
    assert (first["status"], second["status"]) == ("pending", "pending")
    assert first["task_id"] == second["task_id"] == "scan-1"


@pytest.mark.asyncio
async def test_a_scan_that_finishes_during_a_read_is_not_queued_again(world, monkeypatch):
    await _read()
    states = [("STARTED", None), ("SUCCESS", {"result": {"source_id": "src-a", "security_score": 71}})]

    def finishing(task_id, app=None):  # done between one look and the next
        state, info = states.pop(0) if len(states) > 1 else states[0]
        return SimpleNamespace(id=task_id, state=state, info=info)

    monkeypatch.setattr(celery_task_status, "AsyncResult", finishing)

    assert (await _read())["status"] == "pending"
    assert (await _read())["status"] == "success"
    assert world.queued == ["scan-1"]


@pytest.mark.asyncio
async def test_the_read_after_the_scan_completes_returns_its_score(world):
    await _read()
    await _read()
    world.tasks["scan-1"] = ("SUCCESS", {"result": {"source_id": "src-a", "security_score": 71}})

    body = await _read()

    assert (body["status"], body["security_score"]) == ("success", 71)
    assert world.queued == ["scan-1"]


@pytest.mark.asyncio
async def test_a_read_after_a_failed_scan_reports_it_and_queues_nothing(world):
    await _read()
    world.tasks["scan-1"] = ("FAILURE", RuntimeError("internal detail"))

    body = await _read()

    assert (body["status"], body["task_id"]) == ("failed", "scan-1")
    assert "internal detail" not in body["message"]
    assert world.queued == ["scan-1"]


@pytest.mark.asyncio
async def test_the_stored_task_id_does_not_outlive_its_result(world, monkeypatch):
    monkeypatch.setattr(celery_task_status, "current_app", SimpleNamespace(conf=SimpleNamespace(result_expires=600)))
    await _read()
    (key,) = world.redis.values

    assert world.redis.expiries[key] == 600

    del world.redis.values[key]  # Redis drops it when the result's time is up
    body = await _read()

    assert (body["status"], body["task_id"]) == ("pending", "scan-2")


@pytest.mark.parametrize(
    "kept_for,seconds",
    [
        ("600", 600),
        (timedelta(hours=1), 3600),
        (10**9, 86400),
        ("0", 86400),
        (0, 86400),
        ("-5", 86400),
        ("soon", 86400),
        (None, 86400),
    ],
)
def test_the_stored_task_id_always_has_a_lifetime_redis_takes(monkeypatch, kept_for, seconds):
    conf = SimpleNamespace(result_expires=kept_for)
    monkeypatch.setattr(celery_task_status, "current_app", SimpleNamespace(conf=conf))

    assert celery_task_status._latest_task_key_ttl() == seconds


def _no_backend(_task_id, app=None):
    """A task whose result backend does not answer."""

    class _Result:
        id = "scan-1"

        @property
        def state(self):
            raise ConnectionError("internal detail")

    return _Result()


@pytest.mark.parametrize("unreadable", ["task-id", "task-result", "connection"])
@pytest.mark.asyncio
async def test_a_read_that_cannot_see_the_scan_is_a_503_and_queues_nothing(world, monkeypatch, unreadable):
    await _read()
    if unreadable == "task-id":
        monkeypatch.setattr(world.redis, "get", AsyncMock(side_effect=ConnectionError("internal detail")))
    elif unreadable == "task-result":
        monkeypatch.setattr(celery_task_status, "AsyncResult", _no_backend)
    else:
        monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=None))

    with pytest.raises(HTTPException) as refused:
        await _read()

    assert refused.value.status_code == 503
    assert "internal detail" not in str(refused.value.detail)
    assert world.queued == ["scan-1"]


@pytest.mark.asyncio
async def test_other_readers_of_an_unreadable_task_still_get_no_result(world, monkeypatch):
    await _read()
    monkeypatch.setattr(celery_task_status, "AsyncResult", _no_backend)
    (key,) = world.redis.values

    assert await celery_task_status.get_latest_task_result(key.removesuffix("latest_task_id")) is None


@pytest.mark.asyncio
async def test_a_scan_whose_id_could_not_be_stored_says_so(world, monkeypatch):
    said = MagicMock()
    monkeypatch.setattr(world.redis, "set", AsyncMock(side_effect=ConnectionError("internal detail")))
    monkeypatch.setattr(celery_task_status.logger, "warning", said)

    body = await _read()

    assert (body["status"], body["task_id"]) == ("pending", "scan-1")
    assert "could not be stored" in body["message"] and "poll" not in body["message"]
    assert "ConnectionError" in said.call_args.args and "internal detail" not in str(said.call_args)


@pytest.mark.asyncio
async def test_the_broker_and_the_result_backend_are_asked_off_the_loop(world, monkeypatch):
    loop_thread, off_loop = threading.get_ident(), []

    class _Result:
        id, info = "scan-1", None

        @property
        def state(self):
            off_loop.append(threading.get_ident() != loop_thread)
            return "PENDING"

    def delay(*_args):
        off_loop.append(threading.get_ident() != loop_thread)
        return SimpleNamespace(id="scan-1")

    monkeypatch.setattr(mod.run_security_analysis, "delay", delay)
    monkeypatch.setattr(celery_task_status, "AsyncResult", lambda _task_id, app=None: _Result())

    await _read()
    await _read()

    assert off_loop == [True, True]
