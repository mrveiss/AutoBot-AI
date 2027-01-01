# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``get_worker_manager`` gives its manager a Redis client, also one passed later (#24441).

Without one nothing the probe finds is kept.
"""

from unittest.mock import AsyncMock

import pytest

from services import npu_worker_manager
from services.npu_worker_manager import NPUWorkerManager


@pytest.fixture(autouse=True)
def _no_manager_yet(monkeypatch):
    """A getter that has built nothing, without reading a registry or starting a monitor."""
    getter = npu_worker_manager.get_worker_manager
    if hasattr(getter, "set_for_test"):  # a lazy singleton (#22597)
        getter.set_for_test(None)
    else:
        monkeypatch.setattr(npu_worker_manager, "_worker_manager", None)
    monkeypatch.setattr(NPUWorkerManager, "_load_workers_from_config", AsyncMock())
    monkeypatch.setattr(NPUWorkerManager, "start_health_monitoring", AsyncMock())
    yield
    if hasattr(getter, "set_for_test"):
        getter.set_for_test(None)


def _shared_client(monkeypatch, client) -> None:
    monkeypatch.setattr(npu_worker_manager, "get_async_redis_client", AsyncMock(return_value=client))


async def test_a_first_caller_without_a_client_gets_the_shared_one(monkeypatch):
    shared = object()
    _shared_client(monkeypatch, shared)

    assert (await npu_worker_manager.get_worker_manager()).redis_client is shared


async def test_a_manager_without_a_client_takes_one_passed_later(monkeypatch):
    _shared_client(monkeypatch, None)
    manager = await npu_worker_manager.get_worker_manager()
    assert manager.redis_client is None
    later = object()

    assert await npu_worker_manager.get_worker_manager(redis_client=later) is manager
    assert manager.redis_client is later
