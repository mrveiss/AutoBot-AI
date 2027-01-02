# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pulse probe asks the Windows worker in a shape it accepts, and says when it could not probe (#24342).

The manager's real probe and the real client run against the worker's real routes.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.npu.worker_requests import not_taken
from models.npu_models import WorkerStatus
from npu_integration import NPUWorkerClient
from services import npu_worker_manager, npu_worker_probe
from services.npu_worker_manager import NPUWorkerManager
from testkit.npu_worker_http import (
    LetterManager,
    WorkerHttp,
    add_model_file,
    container_worker,
    windows_worker,
    windows_worker_modules,
)
from testkit.npu_worker_manager_state import WORKER_ID, manager_of, probe_record, seen_online

WORKER_URL = "http://worker"
_ID = WORKER_ID
_MODEL = "nomic-embed-text"


class _BrokenManager(LetterManager):
    def generate_embedding(self, _text: str, model_name: str) -> list[float]:
        raise RuntimeError(f"{model_name} broke")


@pytest.fixture(autouse=True)
def _in_the_worker(monkeypatch):
    monkeypatch.setattr(npu_worker_manager, "publish_event", AsyncMock())
    with windows_worker_modules().active():
        yield


async def _manager(worker) -> tuple[NPUWorkerManager, WorkerHttp]:
    """A manager whose one worker, seen online, is *worker*'s app."""
    http = WorkerHttp(worker.app)
    client = NPUWorkerClient(WORKER_URL)
    client._http_client = http
    return await seen_online(manager_of(client, WORKER_URL)), http


async def _shown(manager) -> tuple[WorkerStatus, str | None]:
    status = await manager._get_worker_status(_ID)
    return status.status, status.error_message


async def _failures(manager) -> str | None:
    return (await probe_record(manager)).get("failures")


async def _loaded(model_manager=None):
    worker = windows_worker(model_manager)
    await worker.load_and_optimize_model(_MODEL)
    return worker


async def test_the_probe_of_a_loaded_model_is_answered_and_passes():
    manager, http = await _manager(await _loaded(LetterManager()))

    await manager._pulse_check_worker(_ID)

    assert http.calls == [("GET", "/health", 200), ("GET", "/health", 200), ("POST", "/inference", 200)]
    assert (await probe_record(manager), await _shown(manager)) == ({}, (WorkerStatus.ONLINE, None))
    manager._store_pulse_latency.assert_awaited_once()


async def test_a_model_that_cannot_answer_counts_as_a_failure():
    manager, http = await _manager(await _loaded(_BrokenManager()))

    await manager._pulse_check_worker(_ID)

    assert http.calls[-1] == ("POST", "/inference", 500)
    assert await _failures(manager) == "1"


@pytest.mark.parametrize(
    ("loaded", "why"),
    [(False, "the worker reports no loaded model"), (True, f"the answers of {_MODEL} are not confirmed as real")],
    ids=["no-model", "simulated"],
)
async def test_a_worker_that_was_not_probed_says_why_and_is_neither_passed_nor_failed(loaded, why):
    manager, _ = await _manager(await _loaded() if loaded else windows_worker())

    await manager._pulse_check_worker(_ID)

    assert await _shown(manager) == (WorkerStatus.ONLINE, f"Not probed: {why}")
    assert await _failures(manager) is None
    manager._store_pulse_latency.assert_not_awaited()


async def test_a_worker_that_cannot_be_asked_says_so():
    manager, _ = await _manager(windows_worker())
    manager._worker_clients[_ID].check_health = AsyncMock(return_value={"status": "unavailable"})

    await manager._pulse_check_worker(_ID)

    assert (await _shown(manager))[1] == "Not probed: the worker could not be asked for its health"


async def test_the_next_health_check_keeps_the_note_until_a_probe_runs():
    worker = windows_worker(LetterManager())
    manager, _ = await _manager(worker)
    await manager._pulse_check_worker(_ID)

    await manager._check_worker_health(_ID)
    assert (await _shown(manager))[1] == "Not probed: the worker reports no loaded model"

    await worker.load_and_optimize_model(_MODEL)
    await manager._pulse_check_worker(_ID)
    await manager._check_worker_health(_ID)
    assert (await _shown(manager))[1] is None


async def test_a_model_that_breaks_after_a_pass_fails_the_next_probe():
    worker = await _loaded(LetterManager())
    manager, http = await _manager(worker)
    await manager._pulse_check_worker(_ID)
    assert await _failures(manager) is None

    worker._model_manager = _BrokenManager()
    await manager._pulse_check_worker(_ID)

    assert http.calls[-1] == ("POST", "/inference", 500)
    assert await _failures(manager) == "1"


async def test_an_answer_from_the_cache_is_no_pass(monkeypatch):
    monkeypatch.setattr(npu_worker_probe, "uuid4", lambda: SimpleNamespace(hex="same"))  # so the text repeats
    manager, _ = await _manager(await _loaded(LetterManager()))
    await manager._pulse_check_worker(_ID)
    await manager.redis_client.hset(f"npu:worker:{_ID}:probe", "failures", 2)

    await manager._pulse_check_worker(_ID)

    assert (await _shown(manager))[1] == f"Not probed: the answer of {_MODEL} came from the worker's cache"
    assert await _failures(manager) == "2"  # neither added to nor cleared


@pytest.mark.parametrize("also_embedding", [False, True], ids=["chat-only", "chat-and-embedding"])
async def test_the_windows_worker_is_never_asked_for_text(also_embedding):
    worker = windows_worker(LetterManager())
    await worker.load_and_optimize_model("llama3.2:1b-instruct-q4_K_M")
    if also_embedding:
        await worker.load_and_optimize_model(_MODEL)
    manager, http = await _manager(worker)

    for _ in range(8):  # the model is picked at random
        await manager._pulse_check_worker(_ID)

    assert await _failures(manager) is None
    assert all(status == 200 for _, _, status in http.calls)
    assert [body["model_id"] for body in http.bodies] == ([_MODEL] * 8 if also_embedding else [])


async def test_the_container_worker_takes_no_tasks_and_is_not_asked(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    await asyncio.to_thread(add_model_file, tmp_path, "llama3")
    await server.model_manager.load_model("llama3", {})
    manager, http = await _manager(server)
    await manager.redis_client.hset(f"npu:worker:{_ID}:probe", "failures", 2)

    await manager._pulse_check_worker(_ID)
    await manager._check_worker_health(_ID)

    assert [method for method, _, _ in http.calls] == ["GET", "GET"]
    assert await _shown(manager) == (WorkerStatus.ONLINE, "The worker takes no tasks")
    assert await _failures(manager) == "2"  # neither added to nor cleared


async def test_a_removed_worker_leaves_no_note_and_no_count(monkeypatch):
    manager, _ = await _manager(windows_worker())
    await manager._pulse_check_worker(_ID)
    assert await probe_record(manager)
    manager._save_workers_to_config = AsyncMock()

    await manager.remove_worker(_ID)

    assert await probe_record(manager) == {}


async def test_an_unsent_canary_leaves_a_run_of_failures_alone():
    client = AsyncMock()  # a worker that takes text only, with a model its canary wants a vector from
    client.check_health.return_value = {"status": "healthy", "task_types": ["chat_inference"], "loaded_models": ["m"]}
    client.offload_heavy_processing.return_value = not_taken("embedding_batch")
    manager = await seen_online(manager_of(client, WORKER_URL))
    manager._pulse_canaries["default"]["probe_mode"] = "embedding"
    await manager.redis_client.hset(f"npu:worker:{_ID}:probe", "failures", 2)

    await manager._pulse_check_worker(_ID)

    assert (await _shown(manager))[1] == "Not probed: the worker returns no vectors for m"
    assert await _failures(manager) == "2"


async def test_a_made_up_vector_is_neither_a_pass_nor_a_failure():
    client = AsyncMock(offload_heavy_processing=AsyncMock(return_value={"success": False, "error": "x", "mock": True}))

    outcome = await npu_worker_probe.canary_failure(client, _MODEL, {}, 5)

    assert outcome.failure is None and "not confirmed as real" in outcome.not_probed
