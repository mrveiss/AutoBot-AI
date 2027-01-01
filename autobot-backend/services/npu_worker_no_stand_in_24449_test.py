# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The container worker loads a real model or none, and answers no request with text it made up (#24449)."""

import asyncio

import pytest

from autobot_shared.npu import worker_requests
from npu_integration import NPUWorkerClient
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
    from unittest.mock import AsyncMock, MagicMock, patch

    from ai_hardware_accelerator import AIHardwareAccelerator, HardwareDevice

    accelerator = AIHardwareAccelerator.__new__(AIHardwareAccelerator)
    accelerator.device_status = {HardwareDevice.NPU: {"available": True, "last_check": None}}
    response = MagicMock(status=200, json=AsyncMock(return_value={"npu_available": True, "task_types": []}))
    response.__aenter__.return_value = response
    with patch("ai_hardware_accelerator.get_http_client") as http:
        http.return_value.get = AsyncMock(return_value=response)
        await accelerator._probe_npu_worker("http://worker")

    assert accelerator.device_status[HardwareDevice.NPU]["available"] is False
