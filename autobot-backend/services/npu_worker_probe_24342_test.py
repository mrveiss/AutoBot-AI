# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pulse probe asks the Windows worker in a shape it accepts, and says when it could not probe (#24342).

The manager's real probe and the real client run against the worker's real routes.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from models.npu_models import NPUWorkerDefinition, NPUWorkerStatus, WorkerStatus
from npu_integration import NPUWorkerClient
from services.npu_worker_manager import NPUWorkerManager
from testkit.npu_worker_http import LetterManager, WorkerHttp, windows_worker, windows_worker_modules

_ID = "w1"
_URL = "http://worker"
_MODEL = "nomic-embed-text"


class _BrokenManager(LetterManager):
    def generate_embedding(self, _text: str, model_name: str) -> list[float]:
        raise RuntimeError(f"{model_name} broke")


@pytest.fixture(autouse=True)
def _in_the_worker():
    with windows_worker_modules().active():
        yield


def _manager(worker) -> tuple[NPUWorkerManager, WorkerHttp]:
    """A manager with one online worker at *worker*'s app; ``manager.stored`` keeps the statuses it stored."""
    http = WorkerHttp(worker.app)
    client = NPUWorkerClient(_URL)
    client._http_client = http
    manager = NPUWorkerManager.__new__(NPUWorkerManager)
    manager._workers = {_ID: NPUWorkerDefinition(id=_ID, name="w", url=_URL, enabled=True, priority=5)}
    manager._worker_clients = {_ID: client}
    manager._pulse_failure_counts, manager._unprobed = {}, {}
    manager._worker_failure_counts, manager._worker_next_check = {}, {}
    manager._pulse_canaries = {"default": {"match_prefixes": []}}
    manager._pulse_defaults = {"pulse_interval_seconds": 300}
    manager._load_balancing_config = MagicMock(timeout_seconds=10)
    manager.stored = []

    async def _current(_worker_id):
        return manager.stored[-1] if manager.stored else NPUWorkerStatus(id=_ID, status=WorkerStatus.ONLINE)

    async def _store(_worker_id, status, _previous):
        manager.stored.append(status)

    manager._get_worker_status, manager._store_and_emit_status = _current, _store
    manager._store_pulse_latency = AsyncMock()
    manager._get_pool_median_latency = manager._get_pulse_p95_latency = AsyncMock(return_value=None)
    return manager, http


async def _loaded(model_manager=None):
    worker = windows_worker(model_manager)
    await worker.load_and_optimize_model(_MODEL)
    return worker


async def test_the_probe_of_a_loaded_model_is_answered_and_passes():
    manager, http = _manager(await _loaded(LetterManager()))

    await manager._pulse_check_worker(_ID)

    assert http.calls == [("GET", "/health", 200), ("GET", "/health", 200), ("POST", "/inference", 200)]
    assert (manager._pulse_failure_counts, manager._unprobed, manager.stored) == ({}, {}, [])
    manager._store_pulse_latency.assert_awaited_once()


async def test_a_model_that_cannot_answer_counts_as_a_failure():
    manager, http = _manager(await _loaded(_BrokenManager()))

    await manager._pulse_check_worker(_ID)

    assert http.calls[-1] == ("POST", "/inference", 500)
    assert manager._pulse_failure_counts == {_ID: 1}


@pytest.mark.parametrize(
    ("loaded", "why"),
    [(False, "the worker reports no loaded model"), (True, f"the answers of {_MODEL} are not confirmed as real")],
    ids=["no-model", "simulated"],
)
async def test_a_worker_that_was_not_probed_says_why_and_is_neither_passed_nor_failed(loaded, why):
    manager, _ = _manager(await _loaded() if loaded else windows_worker())

    await manager._pulse_check_worker(_ID)

    (status,) = manager.stored
    assert (status.status, status.error_message) == (WorkerStatus.ONLINE, f"Not probed: {why}")
    assert manager._pulse_failure_counts == {}
    manager._store_pulse_latency.assert_not_awaited()


async def test_a_worker_that_cannot_be_asked_says_so():
    manager, _ = _manager(windows_worker())
    manager._worker_clients[_ID].check_health = AsyncMock(return_value={"status": "unavailable"})

    await manager._pulse_check_worker(_ID)

    assert manager.stored[-1].error_message == "Not probed: the worker could not be asked for its health"


async def test_the_next_health_check_keeps_the_note_until_a_probe_runs():
    worker = windows_worker(LetterManager())
    manager, _ = _manager(worker)
    await manager._pulse_check_worker(_ID)

    await manager._check_worker_health(_ID)
    assert manager.stored[-1].error_message == "Not probed: the worker reports no loaded model"

    await worker.load_and_optimize_model(_MODEL)
    await manager._pulse_check_worker(_ID)
    await manager._check_worker_health(_ID)
    assert manager.stored[-1].error_message is None
