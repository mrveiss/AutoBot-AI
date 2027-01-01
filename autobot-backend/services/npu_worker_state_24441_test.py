# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the probe found stays over the health checks, ends when it should, and is shared (#24441)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models.npu_models import WorkerStatus
from services import npu_worker_manager
from testkit.npu_worker_manager_state import WORKER_ID, manager_of, probe_record, seen_online

WORKER_URL = "http://worker"
_HEALTHY = {"status": "healthy", "loaded_models": ["gemma-3-4b"]}
_PASS = {"output": "PULSE_OK"}
_FAULT = {"error": "inference failed"}
_NO_TEXT = {"response": "[1, 2]"}  # answered without an error; shows nothing about the model


@pytest.fixture(autouse=True)
def events(monkeypatch) -> list[str]:
    published: list[str] = []

    async def _publish(_channel, event_type, _data, **_options):
        published.append(event_type)

    monkeypatch.setattr(npu_worker_manager, "publish_event", _publish)
    return published


def _client(answer=_FAULT):
    return AsyncMock(check_health=AsyncMock(return_value=_HEALTHY), run_inference=AsyncMock(return_value=answer))


async def _probes(manager, times: int) -> None:
    for _ in range(times):
        await manager._pulse_check_worker(WORKER_ID)


async def _shown(manager) -> tuple[WorkerStatus, str | None]:
    status = (await manager.get_worker(WORKER_ID)).status
    return status.status, status.error_message


@pytest.mark.parametrize(("failures", "state"), [(3, WorkerStatus.DEGRADED), (5, WorkerStatus.OFFLINE)])
async def test_a_marked_worker_stays_marked_while_its_health_check_answers(events, failures, state):
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _probes(manager, failures)
    events.clear()

    for _ in range(3):
        await manager._check_worker_health(WORKER_ID)

    assert await _shown(manager) == (state, f"Pulse-probe: {failures} consecutive failures (last: inference_error)")
    assert events == []  # no event for a state that did not change


async def test_an_offline_worker_is_still_probed_and_a_pass_brings_it_back(events):
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, 5)
    assert await manager.get_healthy_workers_sorted() == []
    events.clear()

    client.run_inference.return_value = _PASS
    await _probes(manager, 1)

    assert await _shown(manager) == (WorkerStatus.ONLINE, None)
    assert events == ["npu.worker.status.changed"]
    assert await probe_record(manager) == {}


@pytest.mark.parametrize("failures", [2, 3], ids=["below-the-threshold", "degraded"])
async def test_an_answered_request_ends_the_run_of_failures(failures):
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, failures)

    client.run_inference.return_value = _NO_TEXT
    await _probes(manager, 1)
    assert await _shown(manager) == (
        WorkerStatus.ONLINE,
        "Not probed: the answer of gemma-3-4b holds no generated text",
    )

    client.run_inference.return_value = _FAULT
    await _probes(manager, 2)
    assert (await probe_record(manager))["failures"] == "2"  # counted from the start again
    assert (await _shown(manager))[0] is WorkerStatus.ONLINE


@pytest.mark.parametrize(
    "health",
    [{"status": "healthy", "loaded_models": []}, {"status": "healthy", "loaded_models": ["nomic-embed-text"]}],
    ids=["nothing-asked", "simulated"],
)
async def test_a_probe_that_shows_nothing_keeps_the_state(health):
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, 3)
    client.check_health.return_value = health
    client.offload_heavy_processing = AsyncMock(return_value={"embeddings": [[1.0]], "mock": True})

    await _probes(manager, 1)

    assert (await _shown(manager))[0] is WorkerStatus.DEGRADED
    assert (await probe_record(manager))["failures"] == "3"


@pytest.mark.parametrize(
    ("answer", "state"),
    [({"status": "unavailable"}, WorkerStatus.ERROR), (TimeoutError(), WorkerStatus.OFFLINE)],
    ids=["refused", "timeout"],
)
async def test_an_unreachable_worker_shows_that_and_comes_back_online(answer, state):
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, 5)

    if isinstance(answer, Exception):
        client.check_health.side_effect = answer
    else:
        client.check_health.return_value = answer
    await manager._check_worker_health(WORKER_ID)
    assert (await _shown(manager))[0] is state
    assert await probe_record(manager) == {}

    client.check_health.side_effect, client.check_health.return_value = None, _HEALTHY
    await manager._check_worker_health(WORKER_ID)
    assert await _shown(manager) == (WorkerStatus.ONLINE, None)


async def test_a_heartbeat_that_reports_an_error_ends_the_run():
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _probes(manager, 3)
    heartbeat = SimpleNamespace(
        worker_id=WORKER_ID,
        status="error",
        current_load=0,
        total_tasks_completed=0,
        total_tasks_failed=0,
        uptime_seconds=1.0,
    )

    await manager.update_worker_status_from_heartbeat(heartbeat)

    assert ((await _shown(manager))[0], await probe_record(manager)) == (WorkerStatus.ERROR, {})


async def test_another_backend_process_and_a_restarted_one_see_and_count_the_same_run():
    first = await seen_online(manager_of(_client(), WORKER_URL))
    second = manager_of(_client(), WORKER_URL, redis=first.redis_client)
    await _probes(first, 2)
    await _probes(second, 1)

    assert (await _shown(first))[0] is WorkerStatus.DEGRADED
    assert (await probe_record(second))["failures"] == "3"


async def test_a_state_lapses_when_the_probe_stops():
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _probes(manager, 3)
    key = f"npu:worker:{WORKER_ID}:probe"

    assert 0 < await manager.redis_client.ttl(key) <= 900  # three probe intervals
    await manager.redis_client.delete(key)  # what the expiry does
    assert await _shown(manager) == (WorkerStatus.ONLINE, None)
