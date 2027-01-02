# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both NPU workers report only what they measured, under the names every reader uses (#24126)."""

import ast
import importlib.util
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_hardware_accelerator import AIHardwareAccelerator, HardwareDevice
from autobot_shared.npu_worker_report import (
    FIGURES,
    device,
    has_npu,
    measured_figures,
    reported_loaded_models,
    thermal_state,
)
from autobot_shared.paths import project_root
from models.npu_models import WorkerStatus
from services.npu_worker_status import status_of_an_answer
from testkit.npu_worker_app import WorkerApp

_WORKER = WorkerApp(
    "worker_inference", "worker_metrics", "worker_routes", "worker_startup", "worker_state", "utils.backend_telemetry"
)
_CONTAINER = project_root() / "autobot-infrastructure" / "autobot-npu-worker" / "docker"
#: What neither worker has a way to measure.
_NOT_MEASURABLE = ("utilization_percent", "temperature_c", "power_usage_w", "memory_used_mb", "memory_total_mb")


class _ModelManager:
    """Answers for every text but one."""

    selected_device = "NPU"

    def device_of(self, _model_name: str) -> str:
        return self.selected_device

    def generate_embedding(self, text: str, _model_name: str) -> list[float]:
        if text == "broken":
            raise RuntimeError("no such model")
        return [1.0, 0.0]


class _WindowsWorker(
    _WORKER["worker_metrics"].WorkerMetricsMixin,
    _WORKER["worker_inference"].WorkerInferenceMixin,
    _WORKER["worker_routes"].WorkerRoutesMixin,
):
    """The worker's real routes and counters over a model manager without a model."""

    def __init__(self) -> None:
        self.app = FastAPI()
        self.worker_id, self.start_time = "w1", time.time()
        self.pairing_status, self.npu_optimization = {}, {}
        self._preload_failed, self._allow_mock_inference = False, False
        self._use_real_inference, self.npu_available = True, True
        self._model_manager = _ModelManager()
        self.loaded_models = {"nomic-embed-text": {"size_mb": 300}}
        self.embedding_cache = _WORKER["worker_state"].LRUCache()
        self.task_stats = _WORKER["worker_state"].ThreadSafeStats()
        self._register_health_routes()
        self._register_inference_routes()


@pytest.fixture
def windows_worker():
    with _WORKER.active():
        yield TestClient(_WindowsWorker().app)


def _embed(client: TestClient, text: str) -> int:
    return client.post("/embedding/generate", json=[text]).status_code


def test_the_windows_worker_reports_no_figure_it_cannot_measure(windows_worker):
    answer = windows_worker.get("/health").json()

    assert set(answer["measured"]) <= set(FIGURES)
    figures = measured_figures(answer)
    assert {name: figures[name] for name in _NOT_MEASURABLE} == dict.fromkeys(_NOT_MEASURABLE)
    assert figures["average_inference_time_ms"] is None  # nothing was timed yet
    assert figures["inference_count"] == 0  # it was counted, and there was none
    assert (device(answer), reported_loaded_models(answer)) == ("NPU", ["nomic-embed-text"])


def test_the_windows_worker_counts_and_times_its_requests(windows_worker):
    assert [_embed(windows_worker, text) for text in ("one", "one", "broken")] == [200, 200, 500]

    figures = measured_figures(windows_worker.get("/health").json())
    assert (figures["inference_count"], figures["failed_count"], figures["queue_depth"]) == (2, 1, 0)
    assert (figures["cache_hits"], figures["cache_misses"]) == (1, 2)
    assert figures["average_inference_time_ms"] > 0
    stats = windows_worker.get("/stats").json()
    assert stats["cache_stats"]["cache_hit_rate"] == pytest.approx(100 / 3)
    assert stats["measured"]["inference_count"] == 2


class _Backend:
    """Takes the heartbeats and answers that they arrived."""

    def __init__(self) -> None:
        self.heartbeats: list[dict] = []

    @asynccontextmanager
    async def post(self, _url: str, json: dict, headers: dict):
        self.heartbeats.append(json)
        yield SimpleNamespace(status=200, json=AsyncMock(return_value={}))


async def test_a_heartbeat_has_the_figures_of_its_moment_and_not_of_the_start():
    with _WORKER.active():
        worker = _WindowsWorker()
    client = _WORKER["utils.backend_telemetry"].BackendTelemetryClient("backend", 1, "w1", "http://worker")
    client._session = backend = _Backend()
    client.report_from(worker.heartbeat_figures)

    await client._send_heartbeat()
    async with worker.task_stats.task():
        await client._send_heartbeat()
    with pytest.raises(RuntimeError):
        async with worker.task_stats.task():
            raise RuntimeError("no model")
    worker.loaded_models = {"other": {}}
    await client._send_heartbeat()

    names = ("current_load", "total_tasks_completed", "total_tasks_failed")
    assert [tuple(sent[name] for name in names) for sent in backend.heartbeats] == [(0, 0, 0), (1, 0, 0), (0, 1, 1)]
    assert backend.heartbeats[-1]["loaded_models"] == ["other"]
    assert measured_figures({"measured": backend.heartbeats[-1]["metrics"]})["inference_count"] == 1


async def test_the_worker_hands_its_figures_to_the_telemetry_when_it_starts():
    telemetry = _WORKER["utils.backend_telemetry"]
    client = MagicMock(start=AsyncMock())

    class _Starting(_WORKER["worker_startup"].WorkerStartupMixin, _WindowsWorker):
        pass

    with _WORKER.active(), patch.object(telemetry, "get_telemetry_client", AsyncMock(return_value=client)):
        worker = _Starting()
        await worker.initialize_telemetry()

    client.report_from.assert_called_once_with(worker.heartbeat_figures)
    client.start.assert_awaited_once_with()


def test_a_container_without_a_compiled_model_names_no_device(tmp_path):
    manager = _container_manager(tmp_path)
    manager.loaded_models = {"stub": {"device": "NPU", "compiled_model": None}}

    assert manager.device_in_use() is None


async def test_made_up_vectors_are_no_inferences():
    with _WORKER.active():
        worker = _WindowsWorker()
    worker._model_manager, worker._allow_mock_inference = None, True

    async with worker.task_stats.task():
        pass

    figures = measured_figures({"measured": await worker.measured()})
    assert (figures["inference_count"], figures["average_inference_time_ms"]) == (None, None)
    assert figures["failed_count"] == 0


async def test_a_request_is_in_work_until_it_ends():
    stats = _WORKER["worker_state"].ThreadSafeStats()

    async with stats.task():
        assert await stats.get("tasks_in_work") == 1

    assert (await stats.get("tasks_in_work"), await stats.get("tasks_completed")) == (0, 1)


def _container_manager(tmp_path) -> Any:
    spec = importlib.util.spec_from_file_location("npu_model_manager_24126", _CONTAINER / "npu_model_manager.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.NPUModelManager(model_cache_dir=str(tmp_path))


async def test_the_container_worker_counts_only_what_a_model_answered(tmp_path, monkeypatch):
    manager = _container_manager(tmp_path)
    entry = {"device": "NPU", "inference_count": 0}
    manager.loaded_models = {"real": {**entry, "compiled_model": object()}, "stub": {**entry, "compiled_model": None}}

    def _infer(_compiled, text: str, _kwargs) -> str:
        if text == "broken":
            raise RuntimeError("no such tensor")
        return "answer"

    monkeypatch.setattr(manager, "_infer_sync", _infer)
    assert set(manager.measured()) <= set(FIGURES)
    assert "average_inference_time_ms" not in manager.measured()
    assert manager.device_in_use() == "NPU"

    await manager.inference("real", "text")
    await manager.inference("stub", "text")
    with pytest.raises(RuntimeError):
        await manager.inference("real", "broken")
    assert "error" in await manager.inference("missing", "text")

    figures = measured_figures({"measured": manager.measured()})
    assert (figures["inference_count"], figures["failed_count"], figures["queue_depth"]) == (1, 2, 0)
    assert figures["average_inference_time_ms"] is not None
    assert {name: figures[name] for name in _NOT_MEASURABLE} == dict.fromkeys(_NOT_MEASURABLE)


def test_the_container_workers_answer_has_the_names_the_readers_ask_for():
    # The server itself needs packages that only its image has, so its answer is read from the source.
    tree = ast.parse((_CONTAINER / "npu_inference_server.py").read_text(encoding="utf-8"))
    answer = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "HealthResponse")
    declared = [field for field in answer.body if isinstance(field, ast.AnnAssign)]
    fields = {field.target.id: ast.unparse(field.annotation) for field in declared}

    assert fields["measured"] == "Dict[str, float]"
    assert fields["npu_present"] == "Optional[bool]"
    assert (fields["loaded_models"], fields["device"]) == ("List[str]", "Optional[str]")


def test_the_figures_an_older_worker_made_up_are_not_taken_for_measured():
    older = {"npu_metrics": {"utilization_percent": 40.0, "temperature_c": 43.0}, "loaded_models": 2}

    assert measured_figures(older) == dict.fromkeys(FIGURES)
    assert (reported_loaded_models(older), device(older), thermal_state(older)) == ([], None, None)


def _core(devices: list[str] | None):
    """OpenVINO's ``Core`` on a machine with these devices; None is a runtime that fails to start."""

    def _start() -> SimpleNamespace:
        if devices is None:
            raise RuntimeError("no runtime")
        return SimpleNamespace(available_devices=devices)

    return _start


@pytest.mark.parametrize(
    ("devices", "expected"), [(["CPU", "NPU"], True), (["CPU", "GPU"], False), (None, None)], ids=str
)
def test_the_container_worker_tells_no_npu_from_a_failed_search(tmp_path, monkeypatch, devices, expected):
    manager = _container_manager(tmp_path)
    names = type(manager)._initialize_openvino.__globals__
    monkeypatch.setitem(names, "OPENVINO_AVAILABLE", True)
    monkeypatch.setitem(names, "Core", _core(devices))
    manager.npu_present = None

    manager._initialize_openvino()

    assert has_npu({"npu_present": manager.npu_present, "npu_available": manager.npu_available}) is expected


@pytest.mark.parametrize(
    ("provider", "devices", "expected"),
    [
        ("OpenVINOExecutionProvider", ["CPU", "GPU.1", "NPU"], True),
        ("OpenVINOExecutionProvider", ["CPU", "GPU"], False),
        ("DmlExecutionProvider", ["NPU"], None),  # this runtime does not show an NPU, so nobody looked for one
        ("CPUExecutionProvider", ["NPU"], None),
    ],
)
def test_the_windows_worker_tells_no_npu_from_not_having_looked(monkeypatch, provider, devices, expected):
    class _Starting(_WORKER["worker_startup"].WorkerStartupMixin, _WindowsWorker):
        pass

    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(Core=_core(devices)))
    with _WORKER.active():
        worker = _Starting()
        worker._detect_npu_provider([provider])
        answer = TestClient(worker.app).get("/health").json()

    assert has_npu(answer) is expected


def test_an_older_worker_does_not_say_whether_it_has_an_npu():
    assert has_npu({"npu_available": True, "device": "GPU"}) is None
    assert has_npu({"npu_available": False, "device": "CPU"}) is None


def test_the_status_of_a_worker_is_read_from_the_same_names():
    measured = {"inference_count": 7, "failed_count": 2, "queue_depth": 3, "uptime_seconds": 12.5}

    status = status_of_an_answer("w1", {"status": "healthy", "measured": measured})
    silent = status_of_an_answer("w1", {"status": "unhealthy", "error": "no model"})

    assert status.status is WorkerStatus.ONLINE
    assert (status.total_tasks_completed, status.total_tasks_failed, status.current_load) == (7, 2, 3)
    assert status.uptime_seconds == 12.5
    assert (silent.status, silent.error_message, silent.current_load) == (WorkerStatus.ERROR, "no model", 0)


async def test_routing_keeps_a_worker_that_does_not_report_its_utilization():
    accelerator = object.__new__(AIHardwareAccelerator)
    accelerator.device_status = {HardwareDevice.NPU: {"available": True}}
    accelerator.device_metrics = {}

    await accelerator._update_npu_metrics({"loaded_models": ["a", "b", "c", "d"], "measured": {}})
    metrics = accelerator.device_metrics[HardwareDevice.NPU]
    assert (metrics.utilization_percent, metrics.temperature_c, metrics.available_memory_mb) == (None, None, None)
    assert accelerator._is_device_under_threshold(HardwareDevice.NPU, 80.0) is True

    await accelerator._update_npu_metrics({"measured": {"utilization_percent": 90.0}})
    assert accelerator._is_device_under_threshold(HardwareDevice.NPU, 80.0) is False
