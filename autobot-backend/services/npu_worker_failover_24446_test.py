# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failover moves a dead worker's tasks and keeps the worker (#24446)."""

import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from models.npu_models import LoadBalancingConfig, WorkerStatus
from services import npu_worker_manager
from services.npu_worker_failover import move_tasks_of_worker
from testkit.npu_worker_manager_state import WORKER_ID, manager_of, seen_online

WORKER_URL = "http://worker"
_QUEUE = "autobot_tasks"
_TASKS = f"{_QUEUE}:worker:{WORKER_ID}:tasks"
_STATUS = f"npu:worker:{WORKER_ID}:status"
_HEALTHY = {"status": "healthy"}
_DOWN = {"status": "unavailable"}


@pytest.fixture(autouse=True)
def _no_events(monkeypatch):
    monkeypatch.setattr(npu_worker_manager, "publish_event", AsyncMock())


def _client(**health):
    return AsyncMock(check_health=AsyncMock(**(health or {"return_value": _DOWN})))


async def _with_a_task(manager):
    redis = manager.redis_client
    await redis.sadd(_TASKS, "t1")
    await redis.hset(f"{_QUEUE}:tasks", "t1", json.dumps({"metadata": {}}))
    await redis.zadd(f"{_QUEUE}:running", {"t1": 1})
    return manager


async def _queued(manager) -> tuple[int, int, int]:
    """Tasks still the worker's, tasks pending again, and how often the task was retried."""
    redis = manager.redis_client
    task = json.loads(await redis.hget(f"{_QUEUE}:tasks", "t1"))
    retries = task["metadata"].get("retry_count", 0)
    return await redis.scard(_TASKS), await redis.zcard(f"{_QUEUE}:pending"), retries


async def _checks(manager, times: int = 2) -> None:
    for _ in range(times):
        await manager._check_worker_health(WORKER_ID)


async def _round(manager) -> None:
    await manager._failover_round(_QUEUE, 3)


async def _shown(manager) -> WorkerStatus:
    return (await manager.get_worker(WORKER_ID)).status.status


async def test_a_failed_over_worker_stays_configured_offline_and_comes_back(tmp_path):
    client = _client()
    manager = await _with_a_task(await seen_online(manager_of(client, WORKER_URL)))
    manager.config_file = tmp_path / "npu_workers.yaml"

    await _checks(manager)
    await _round(manager)

    assert await _queued(manager) == (0, 1, 1)
    assert await _shown(manager) is WorkerStatus.OFFLINE
    assert manager._worker_clients[WORKER_ID] is client
    manager._load_balancing_config = LoadBalancingConfig()
    await manager._save_workers_to_config()
    assert WORKER_ID in await asyncio.to_thread(manager.config_file.read_text, encoding="utf-8")

    client.check_health.return_value = _HEALTHY
    await _checks(manager, 1)
    assert await _shown(manager) is WorkerStatus.ONLINE
    assert [worker.config.id for worker in await manager.get_healthy_workers_sorted()] == [WORKER_ID]


@pytest.mark.parametrize("why", ["disabled", "not-checked", "one-miss", "answers-unwell"])
async def test_a_worker_that_is_not_known_dead_keeps_its_tasks(why):
    unwell = {"return_value": {"status": "unhealthy"}} if why == "answers-unwell" else {}
    manager = await _with_a_task(manager_of(_client(**unwell), WORKER_URL))
    await _checks(manager, {"not-checked": 0, "one-miss": 1}.get(why, 2))
    if why == "disabled":
        manager._workers[WORKER_ID] = manager._workers[WORKER_ID].model_copy(update={"enabled": False})

    await _round(manager)  # there may be no status key at all

    assert await _queued(manager) == (1, 0, 0)
    assert WORKER_ID in manager._workers


async def test_the_state_of_an_unreachable_worker_outlives_the_backoff():
    client = _client(side_effect=TimeoutError())
    manager = await seen_online(manager_of(client, WORKER_URL))

    for _ in range(4):
        await _checks(manager, 1)
        wait = manager._worker_next_check[WORKER_ID] - time.time()
        assert await manager.redis_client.ttl(_STATUS) > wait + 30  # the check that is due, and one tick
        assert await _shown(manager) is WorkerStatus.OFFLINE

    other = manager_of(_client(side_effect=TimeoutError()), WORKER_URL, redis=manager.redis_client)
    await _checks(other, 1)  # another process, with a shorter backoff, writes the same key
    assert await other.redis_client.ttl(_STATUS) > other._worker_next_check[WORKER_ID] - time.time() + 30


async def test_the_tasks_move_once_however_many_processes_and_rounds():
    first = await _with_a_task(await seen_online(manager_of(_client(), WORKER_URL)))
    second = manager_of(_client(), WORKER_URL, redis=first.redis_client)
    await _checks(first)
    await _checks(second)

    await asyncio.gather(_round(first), _round(second))
    await _round(first)

    assert await _queued(first) == (0, 1, 1)


@pytest.mark.parametrize("max_retries", [3, 0])
async def test_a_move_that_fails_in_the_middle_keeps_the_task_and_is_not_counted(max_retries):
    manager = await _with_a_task(manager_of(_client(), WORKER_URL))
    redis = manager.redis_client
    target = f"{_QUEUE}:{'pending' if max_retries else 'failed'}"
    await redis.set(target, "not a queue")  # the write to the queue fails inside the move

    assert await move_tasks_of_worker(redis, _TASKS, _QUEUE, WORKER_ID, max_retries) == 0
    assert await redis.scard(_TASKS) == 1 and await redis.zcard(f"{_QUEUE}:running") == 1

    await redis.delete(target)
    assert await move_tasks_of_worker(redis, _TASKS, _QUEUE, WORKER_ID, max_retries) == 1
    assert await redis.scard(_TASKS) == 0 and await redis.zcard(f"{_QUEUE}:running") == 0
    assert await redis.zcard(target) == 1


async def test_a_task_without_its_stored_entry_is_not_queued_again():
    manager = await _with_a_task(manager_of(_client(), WORKER_URL))
    redis = manager.redis_client
    await redis.hdel(f"{_QUEUE}:tasks", "t1")

    assert await move_tasks_of_worker(redis, _TASKS, _QUEUE, WORKER_ID, 3) == 1

    assert (await redis.zcard(f"{_QUEUE}:pending"), await redis.zcard(f"{_QUEUE}:failed")) == (0, 1)
    assert await redis.hget(f"{_QUEUE}:tasks", "t1") is None


@pytest.mark.parametrize(("enabled", "kept"), [(True, 2), (False, 0)], ids=["unchanged", "switched-off"])
async def test_the_missed_checks_are_forgotten_when_the_worker_is_switched(enabled, kept):
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _checks(manager)
    manager.test_worker_connection = AsyncMock(return_value=AsyncMock(success=True))
    manager._save_workers_to_config = manager._check_worker_health = manager._emit_worker_event = AsyncMock()

    await manager.update_worker(WORKER_ID, manager._workers[WORKER_ID].model_copy(update={"enabled": enabled}))

    assert manager._unreachable.get(WORKER_ID, 0) == kept
