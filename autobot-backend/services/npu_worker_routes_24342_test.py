# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every path and body the NPU worker client sends is one both workers' apps take (#24342).

The real client runs against the Windows worker's routes and against the container worker's server.
"""

import importlib.util
import inspect
import re
import sys
from unittest.mock import MagicMock

import pytest

from autobot_shared.npu import integration
from autobot_shared.paths import project_root
from npu_integration import NPUWorkerClient
from testkit.npu_worker_http import LetterManager, WorkerHttp, windows_worker, windows_worker_modules

_MODEL = "nomic-embed-text"
_CONTAINER = project_root() / "autobot-infrastructure" / "autobot-npu-worker" / "docker"
_NOT_TAKEN = {404, 405, 422}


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
    sent = set(re.findall(r"npu_endpoint\}(/[a-z_/]+)", inspect.getsource(integration)))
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
    assert answers["batch"] == {"success": True, "embeddings": [[1.0, 1.0, 0.1]], "mock": False}
    # It generates no text, and says so
    assert [answers[name]["success"] for name in ("inference", "text", "knowledge")] == [False, False, False]


async def test_a_simulating_windows_worker_marks_its_batch_and_its_load(_in_the_windows_worker):
    client, _ = _client(_windows_app(None).app)

    answers = await _every_call(client)

    assert (answers["load"]["mock"], answers["batch"]["mock"]) == (True, True)
    assert answers["models"]["supported_models"]


async def test_an_unsigned_load_is_refused(_in_the_windows_worker):
    worker = _windows_app(LetterManager(), signed=False)
    client, http = _client(worker.app)

    await client.load_model(_MODEL)

    assert http.calls[0][2] in (401, 503)  # 503 on a worker that has no key yet
    assert worker.loaded_models == {}


def _load(monkeypatch, name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _CONTAINER / filename)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


async def test_the_container_worker_takes_every_request(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "structlog", MagicMock())  # the image's logger; the server configures it
    manager = _load(monkeypatch, "npu_model_manager", "npu_model_manager.py")
    monkeypatch.setattr(manager, "OPENVINO_AVAILABLE", False)  # stand-in models, no device
    server = _load(monkeypatch, "npu_inference_server_24342", "npu_inference_server.py")
    monkeypatch.setattr(server, "model_manager", manager.NPUModelManager(model_cache_dir=str(tmp_path)))
    client, http = _client(server.app)

    answers = await _every_call(client)

    _check_paths(http)
    assert {status for _, _, status in http.calls} == {200}
    assert answers["batch"] == {"success": False, "error": "The worker returned no embedding"}
