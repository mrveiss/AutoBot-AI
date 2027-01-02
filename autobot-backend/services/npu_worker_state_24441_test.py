# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the probe found stays over the health checks, ends when it should, and is shared (#24441)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fakeredis
import pytest

from models.npu_models import WorkerStatus
from services import npu_worker_manager
from services.npu_worker_probe_record import ProbeTurns
from testkit.npu_worker_manager_state import WORKER_ID, manager_of, probe_record, seen_online

WORKER_URL = "http://worker"
_OTHER_URL = "http://moved"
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
    [({"status": "unavailable"}, WorkerStatus.OFFLINE), (TimeoutError(), WorkerStatus.OFFLINE)],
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


async def test_one_process_probes_a_worker_and_the_others_see_its_run():
    first = await seen_online(manager_of(_client(), WORKER_URL))
    second = manager_of(_client(), WORKER_URL, redis=first.redis_client)

    for _ in range(3):
        await first._probe_round()
        await second._probe_round()

    assert (await probe_record(second))["failures"] == "3"  # not six
    assert (await _shown(second))[0] is WorkerStatus.DEGRADED
    second._worker_clients[WORKER_ID].run_inference.assert_not_called()


async def test_a_turn_stays_held_over_a_refresh_that_redis_did_not_answer():
    turns, redis = ProbeTurns(), fakeredis.FakeAsyncRedis()
    assert await turns.take(redis, WORKER_ID, {}) is True

    with patch.object(redis, "eval", AsyncMock(side_effect=ConnectionError())):
        assert await turns.take(redis, WORKER_ID, {}) is False  # not known to be held: no probe now

    assert await turns.take(redis, WORKER_ID, {}) is True  # the key names this process, which kept the turn


async def test_a_released_turn_goes_to_another_process_which_counts_on():
    first = await seen_online(manager_of(_client(), WORKER_URL))
    restarted = manager_of(_client(), WORKER_URL, redis=first.redis_client)
    await first._probe_round()
    await first._probe_turns.release()

    await restarted._probe_round()

    assert (await probe_record(restarted))["failures"] == "2"


async def test_without_redis_every_round_probes():
    manager = manager_of(_client(), WORKER_URL)
    manager.redis_client = None

    await manager._probe_round()
    await manager._probe_round()

    assert manager._worker_clients[WORKER_ID].run_inference.await_count == 2


@pytest.mark.parametrize("change", ["removed", "moved"])
async def test_a_probe_in_flight_writes_nothing_for_a_changed_worker(change):
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))

    async def _change_then_fail(**_request):
        if change == "removed":
            del manager._workers[WORKER_ID]
        else:
            manager._workers[WORKER_ID] = manager._workers[WORKER_ID].model_copy(update={"url": _OTHER_URL})
        return _FAULT

    client.run_inference.side_effect = _change_then_fail

    await _probes(manager, 1)

    client.run_inference.assert_awaited_once()
    assert await probe_record(manager) == {}


@pytest.mark.parametrize(("url", "kept"), [(WORKER_URL, True), (_OTHER_URL, False)], ids=["same-url", "new-url"])
async def test_an_update_drops_the_record_only_for_a_new_url(url, kept):
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _probes(manager, 3)
    manager.test_worker_connection = AsyncMock(return_value=SimpleNamespace(success=True))
    manager._save_workers_to_config = manager._check_worker_health = AsyncMock()

    await manager.update_worker(WORKER_ID, manager._workers[WORKER_ID].model_copy(update={"url": url}))

    assert bool(await probe_record(manager)) is kept


async def test_an_added_worker_starts_without_the_record_of_an_earlier_one():
    manager = await seen_online(manager_of(_client(), WORKER_URL))
    await _probes(manager, 3)
    definition = manager._workers.pop(WORKER_ID)
    manager.test_worker_connection = AsyncMock(return_value=SimpleNamespace(success=True))
    manager._save_workers_to_config = manager._check_worker_health = AsyncMock()

    await manager.add_worker(definition)

    assert await probe_record(manager) == {}


# #24446: a failover removed the worker and its record; it keeps both now, and the health check that finds the
# worker unreachable is what ends the record.
async def test_a_failover_keeps_the_worker_and_the_health_check_ends_its_record():
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, 3)

    await manager._failover_dead_worker(WORKER_ID, "tasks", 1)
    assert WORKER_ID in manager._workers and await probe_record(manager) != {}

    client.check_health.return_value = {"status": "unavailable"}
    await manager._check_worker_health(WORKER_ID)
    assert await probe_record(manager) == {}


async def test_a_marked_worker_that_cannot_be_probed_shows_both_reasons():
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    await _probes(manager, 3)
    client.check_health.return_value = {"status": "healthy", "loaded_models": []}

    await _probes(manager, 1)

    state, message = await _shown(manager)
    assert state is WorkerStatus.DEGRADED
    assert "3 consecutive failures" in message and "Not probed: the worker reports no loaded model" in message
    assert (await manager.get_worker(WORKER_ID)).to_event_dict()["error_message"] == message


async def test_a_state_lapses_while_the_probe_can_only_note():
    client = _client()
    manager = await seen_online(manager_of(client, WORKER_URL))
    manager._pulse_defaults["pulse_interval_seconds"] = 1  # so a record lives three seconds
    await _probes(manager, 3)
    client.check_health.return_value = {"status": "healthy", "loaded_models": []}

    async def _noting_until_online() -> None:
        while (await _shown(manager))[0] is not WorkerStatus.ONLINE:
            await _probes(manager, 1)  # a note each time
            await asyncio.sleep(0.2)

    await asyncio.wait_for(_noting_until_online(), timeout=15)
    await _probes(manager, 1)

    assert await _shown(manager) == (WorkerStatus.ONLINE, "Not probed: the worker reports no loaded model")


async def test_a_stop_closes_the_clients_when_redis_does_not_answer_the_release(monkeypatch):
    monkeypatch.setattr(npu_worker_manager, "SHUTDOWN_SETUP_WAIT_SECONDS", 0)
    client = _client()
    manager = manager_of(client, WORKER_URL)
    manager._health_check_task = manager._failover_monitor_task = manager._pulse_task = None

    async def _no_answer() -> None:
        await asyncio.Event().wait()

    manager._probe_turns.release = _no_answer

    await asyncio.wait_for(manager.stop_health_monitoring(), timeout=5)  # the guard against a hang, not a wait

    client.close.assert_awaited_once()
    assert manager._worker_clients == {}
