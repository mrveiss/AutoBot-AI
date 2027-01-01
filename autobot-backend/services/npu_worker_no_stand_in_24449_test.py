# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The container worker loads a real model or none, and answers no request with text it made up (#24449)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import npu_workers
from autobot_shared.npu import worker_requests
from npu_integration import NPUWorkerClient
from services.npu_client import NPUClient
from services.npu_worker_status import status_of_an_answer
from testkit.npu_worker_http import WorkerHttp, add_model_file, container_worker

_MODEL = "llama3"


@pytest.fixture(autouse=True)
def _nothing_remembered(monkeypatch):
    monkeypatch.setattr(worker_requests, "_task_types", {})


def _client(app) -> tuple[NPUWorkerClient, WorkerHttp]:
    http = WorkerHttp(app)
    client = NPUWorkerClient("http://worker")
    client._http_client = http
    return client, http


class _Opened:
    """The pending answer of a request, as ``async with session.get(...)`` reads it."""

    def __init__(self, request) -> None:
        self._request = request

    async def __aenter__(self):
        return await self._request

    async def __aexit__(self, *_exc):
        return False


@pytest.mark.parametrize(
    ("openvino", "why"),
    [
        (False, "OpenVINO is not available on this worker"),
        (True, "There is no file for this model in the model folder"),
    ],
    ids=["no-openvino", "no-model-file"],
)
async def test_a_model_that_is_not_really_loaded_is_not_reported_loaded(monkeypatch, tmp_path, openvino, why):
    server, module = container_worker(monkeypatch, tmp_path)
    if not openvino:
        monkeypatch.setattr(module, "OPENVINO_AVAILABLE", False)
    client, http = _client(server.app)

    assert await client.load_model(_MODEL) == {"success": False, "error": why}
    assert (await client.check_health())["loaded_models"] == []
    answer = await client.run_inference(model_id=_MODEL, input_text="hello")

    assert answer == {"error": f"Model {_MODEL} not loaded", "success": False}
    assert http.calls[-1] == ("POST", "/inference", 500)


async def test_a_loaded_model_gives_no_text_and_no_time(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    await asyncio.to_thread(add_model_file, tmp_path, _MODEL)
    client, _ = _client(server.app)
    assert (await client.load_model(_MODEL))["status"] == "success"

    answer = await client.run_inference(model_id=_MODEL, input_text="hello")
    health = await client.check_health()

    assert answer["success"] is False and "response" not in answer
    assert (health["loaded_models"], health["task_types"]) == ([_MODEL], [])
    assert "average_inference_time_ms" not in health["measured"]
    assert health["measured"]["inference_count"] == 0


async def test_a_configured_model_without_a_file_does_not_stop_the_start(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)

    await server._load_at_start(_MODEL)

    assert server.model_manager.loaded_models == {}


async def test_the_hardware_accelerator_does_not_route_to_a_worker_that_takes_nothing():
    from unittest.mock import MagicMock, patch

    from ai_hardware_accelerator import AIHardwareAccelerator, HardwareDevice

    accelerator = AIHardwareAccelerator.__new__(AIHardwareAccelerator)
    accelerator.device_status = {HardwareDevice.NPU: {"available": True, "last_check": None}}
    response = MagicMock(status=200, json=AsyncMock(return_value={"npu_available": True, "task_types": []}))
    response.__aenter__.return_value = response
    with patch("ai_hardware_accelerator.get_http_client") as http:
        http.return_value.get = AsyncMock(return_value=response)
        await accelerator._probe_npu_worker("http://worker")

    assert accelerator.device_status[HardwareDevice.NPU]["available"] is False


async def test_embeddings_are_not_available_from_a_worker_that_takes_none(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    http = WorkerHttp(server.app)
    client = NPUClient("http://worker")

    async def _session():
        return SimpleNamespace(get=lambda url, **_options: _Opened(http.get(url)))

    monkeypatch.setattr(client, "_get_session", _session)
    monkeypatch.setattr("services.npu_client.assert_egress_policy", AsyncMock())

    assert await client.is_available(force_check=True) is False


async def test_the_pool_summary_does_not_count_a_worker_that_takes_nothing(monkeypatch):
    workers = [
        SimpleNamespace(
            config=SimpleNamespace(url=url, enabled=True, max_concurrent_tasks=2),
            status=SimpleNamespace(status="online", current_load=0),
        )
        for url in ("http://nothing:1", "http://vectors:1")
    ]
    manager = SimpleNamespace(
        list_workers=AsyncMock(return_value=workers),
        get_load_balancing_config=lambda: SimpleNamespace(strategy="round_robin"),
    )
    worker_requests.remember_task_types("http://nothing:1", {"task_types": []})
    monkeypatch.setattr(npu_workers, "get_worker_manager", AsyncMock(return_value=manager))

    summary = await npu_workers.get_npu_status(admin_check=True)

    assert (summary["online_workers"], summary["offline_workers"], summary["total_capacity"]) == (1, 0, 2)
    assert status_of_an_answer("w1", {"status": "healthy", "task_types": []}).error_message == (
        "The worker takes no tasks"
    )


async def test_a_file_outside_the_model_folder_is_refused_whether_or_not_it_exists(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path / "models")
    client, http = _client(server.app)

    await client.load_model("../not-there")

    assert http.calls[-1] == ("POST", "/models/load", 400)
