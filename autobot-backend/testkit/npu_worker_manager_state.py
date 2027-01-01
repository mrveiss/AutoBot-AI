# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker manager with one worker over a fake Redis, for tests of probe and health state (#24441)."""

from unittest.mock import AsyncMock, MagicMock

import fakeredis

from models.npu_models import NPUWorkerDefinition, NPUWorkerStatus, WorkerStatus
from services.npu_worker_manager import NPUWorkerManager
from services.npu_worker_probe_record import ProbeTurns, read_probe_record

WORKER_ID = "w1"


def manager_of(client, url: str, redis=None) -> NPUWorkerManager:
    """A manager of one worker at *url*, answered by *client*; a shared *redis* stands for a second backend."""
    manager = NPUWorkerManager.__new__(NPUWorkerManager)
    manager._config_unread = False  # its registry was read: a change is not refused (#22597)
    definition = NPUWorkerDefinition(id=WORKER_ID, name="w", url=url, enabled=True, priority=5)
    manager._workers = {WORKER_ID: definition}
    manager._worker_clients = {WORKER_ID: client}
    manager._worker_failure_counts, manager._worker_next_check = {}, {}
    manager._probe_turns, manager._unreachable = ProbeTurns(), {}
    manager._pulse_canaries = {"default": {"match_prefixes": []}}
    manager._pulse_defaults = {"pulse_interval_seconds": 300}
    manager._load_balancing_config = MagicMock(timeout_seconds=10, health_check_interval=30)
    manager.redis_client = redis or fakeredis.FakeAsyncRedis()
    manager._store_pulse_latency = AsyncMock()
    manager._get_pool_median_latency = manager._get_pulse_p95_latency = AsyncMock(return_value=None)
    return manager


async def seen_online(manager: NPUWorkerManager) -> NPUWorkerManager:
    """As after one health check that found the worker online."""
    await manager._store_worker_status(WORKER_ID, NPUWorkerStatus(id=WORKER_ID, status=WorkerStatus.ONLINE))
    return manager


async def probe_record(manager: NPUWorkerManager) -> dict[str, str]:
    return await read_probe_record(manager.redis_client, WORKER_ID)
