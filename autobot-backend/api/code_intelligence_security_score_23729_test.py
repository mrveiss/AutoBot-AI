# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A read of GET /security/score never queues a second scan (#23729)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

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

    def result_of(task_id):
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

    def finishing(task_id):  # done between one look and the next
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
