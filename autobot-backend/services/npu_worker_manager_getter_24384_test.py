# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``get_worker_manager`` gives its manager a Redis client, and start-up gives one to a manager without (#24441).

Without one nothing the probe finds is kept.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from initialization import lifespan
from services import npu_worker_manager
from services.npu_worker_manager import NPUWorkerManager


@pytest.fixture(autouse=True)
def _no_manager_yet(monkeypatch):
    """A getter that has built nothing, without reading a registry or starting a monitor."""
    getter = npu_worker_manager.get_worker_manager
    getter.set_for_test(None)
    monkeypatch.setattr(NPUWorkerManager, "_load_workers_from_config", AsyncMock())
    monkeypatch.setattr(NPUWorkerManager, "start_health_monitoring", AsyncMock())
    yield
    getter.set_for_test(None)


def _shared_client(monkeypatch, client) -> None:
    monkeypatch.setattr(npu_worker_manager, "get_async_redis_client", AsyncMock(return_value=client))


async def test_a_first_caller_without_a_client_gets_the_shared_one(monkeypatch):
    shared = object()
    _shared_client(monkeypatch, shared)

    assert (await npu_worker_manager.get_worker_manager()).redis_client is shared


async def test_a_manager_built_without_a_client_gets_the_one_start_up_has(monkeypatch):
    _shared_client(monkeypatch, None)
    manager = await npu_worker_manager.get_worker_manager()
    assert manager.redis_client is None
    later, queue = object(), SimpleNamespace(npu_worker_manager=None)
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=later))
    monkeypatch.setattr("utils.task_queue.get_task_queue", lambda: queue)

    await lifespan._wire_npu_task_queue()

    assert queue.npu_worker_manager is manager
    assert manager.redis_client is later
