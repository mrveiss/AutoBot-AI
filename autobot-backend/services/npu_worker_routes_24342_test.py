# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every path and body the NPU worker client sends is one both workers' apps take (#24342).

The real client runs against the Windows worker's routes and against the container worker's server.
"""

import asyncio
import inspect
import re
from unittest.mock import AsyncMock

import pytest

from autobot_shared.npu import integration, worker_requests
from npu_integration import NPUWorkerClient
from services import npu_worker_pairing
from testkit.npu_worker_http import (
    LetterManager,
    WorkerHttp,
    add_model_file,
    container_worker,
    windows_worker,
    windows_worker_modules,
)

_MODEL = "nomic-embed-text"
_NOT_TAKEN = {404, 405, 422}


@pytest.fixture(autouse=True)
def _a_service_key(monkeypatch):
    """A load is signed since #24440; the backend's key store stays out of these tests."""
    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value="x" * 64))


def _client(app) -> tuple[NPUWorkerClient, WorkerHttp]:
    http = WorkerHttp(app)
    client = NPUWorkerClient("http://worker")
    client._http_client = http
    return client, http


async def _every_call(client: NPUWorkerClient) -> dict:
    """Everything the client can send to a worker, and what it got back."""
    return {
        "health": await client.check_health(),
        "models": await client.get_available_models(),
        "load": await client.load_model(_MODEL),
        "inference": await client.run_inference(model_id=_MODEL, input_text="a"),
        "text": await client.offload_heavy_processing("text_analysis", {"text": "a", "model_id": _MODEL}),
        "knowledge": await client.offload_heavy_processing("knowledge_processing", {"model_id": _MODEL}),
        "batch": await client.offload_heavy_processing("embedding_batch", {"texts": ["ab"], "model_id": _MODEL}),
    }


def _check_paths(http: WorkerHttp) -> None:
    source = inspect.getsource(integration) + inspect.getsource(worker_requests)
    sent = set(re.findall(r"endpoint\}(/[a-z_/]+)", source))
    assert {path for _, path, _ in http.calls} == sent, "a path the client sends is not asked here"
    assert [call for call in http.calls if call[2] in _NOT_TAKEN] == []


@pytest.fixture
def _in_the_windows_worker():
    with windows_worker_modules().active():
        yield


def _windows_app(manager, signed: bool = True):
    worker = windows_worker(manager)
    if signed:
        for guard in windows_worker_modules()["worker_caller_auth"].MAIN_HOST_ONLY:
            worker.app.dependency_overrides[guard.dependency] = lambda: None
    return worker


async def test_the_windows_worker_takes_every_request(_in_the_windows_worker):
    client, http = _client(_windows_app(LetterManager()).app)

    answers = await _every_call(client)

    _check_paths(http)
    assert list(answers["models"]["loaded_models"]) == []
    assert answers["load"] == {"status": "success", "model_id": _MODEL, "mock": False}
    assert answers["batch"] == {"success": True, "embeddings": [[1.0, 1.0, 0.1]], "mock": False, "cache_hit": False}
    # It generates no text, and says so
    assert [answers[name]["success"] for name in ("inference", "text", "knowledge")] == [False, False, False]


async def test_a_simulating_windows_worker_marks_its_batch_and_its_load(_in_the_windows_worker):
    client, _ = _client(_windows_app(None).app)

    answers = await _every_call(client)

    assert (answers["load"]["mock"], answers["batch"]["mock"]) == (True, True)
    assert answers["batch"]["success"] is False and "embeddings" not in answers["batch"]
    assert answers["models"]["supported_models"]


async def test_an_unsigned_load_is_refused(monkeypatch, _in_the_windows_worker):
    monkeypatch.setattr(worker_requests, "_sign", None)  # as a sender without the workers' key
    worker = _windows_app(LetterManager(), signed=False)
    client, http = _client(worker.app)

    await client.load_model(_MODEL)

    assert http.calls[-1][2] in (401, 503)  # 503 on a worker that has no key yet
    assert worker.loaded_models == {}


async def test_the_container_worker_takes_every_request(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    await asyncio.to_thread(add_model_file, tmp_path, _MODEL)
    client, http = _client(server.app)

    answers = await _every_call(client)

    _check_paths(http)
    assert {path for _, path, status in http.calls if status != 200} == {"/inference"}  # it makes no text (#24449)
    assert [answers[name] for name in ("text", "knowledge")] == [
        worker_requests.not_taken("text_analysis"),
        worker_requests.not_taken("knowledge_processing"),
    ]
    assert answers["batch"] == worker_requests.not_taken("embedding_batch")  # it says it makes no vectors
