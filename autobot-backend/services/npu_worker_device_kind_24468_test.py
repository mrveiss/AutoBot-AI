# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A numbered GPU is a GPU to the Windows NPU worker (#24468).

Its real device selection, device information and provider detection run over a stand-in ONNX Runtime and OpenVINO.
"""

import sys
from types import SimpleNamespace

import pytest

from testkit.npu_worker_app import WorkerApp

_WORKER = WorkerApp("device_kind", "model_manager", "onnx_device_selection", "worker_startup")
_OPENVINO = "OpenVINOExecutionProvider"
_BY_KIND = ["NPU", "GPU", "CPU"]
_SHIPPED = ["GPU.1", "GPU.0", "NPU", "GPU", "CPU"]


def _machine(monkeypatch, devices: list[str], priority: list[str], parallel: dict | None = None) -> None:
    ort = SimpleNamespace(get_available_providers=lambda: [_OPENVINO])
    core = SimpleNamespace(available_devices=devices, get_property=lambda device, _key: f"Intel {device}")
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(Core=lambda: core))
    selection = _WORKER["onnx_device_selection"]
    monkeypatch.setattr(selection, "get_device_priority", lambda: priority)
    monkeypatch.setattr(selection, "get_parallel_device_config", lambda: parallel or {"enabled": False})


@pytest.mark.parametrize(
    ("devices", "priority", "selected", "kind", "available"),
    [
        (["CPU", "GPU"], _BY_KIND, "GPU", "gpu", True),
        (["CPU", "GPU.0", "GPU.1"], _BY_KIND, "GPU.0", "gpu", True),
        (["CPU", "GPU.0", "GPU.1"], _SHIPPED, "GPU.1", "gpu", True),
        (["CPU", "GPU.0", "GPU.1", "NPU"], _BY_KIND, "NPU", "npu", True),
        (["CPU", "GPU.0", "GPU.1", "NPU"], _SHIPPED, "GPU.1", "gpu", True),
        (["CPU"], _SHIPPED, "CPU", "cpu", False),
    ],
    ids=["one-gpu", "two-gpus", "two-gpus-shipped", "gpus-and-npu", "gpus-and-npu-shipped", "processor-only"],
)
def test_the_worker_knows_a_device_by_its_kind(monkeypatch, tmp_path, devices, priority, selected, kind, available):
    with _WORKER.active():
        _machine(monkeypatch, devices, priority)
        info = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path).get_device_info()
        startup = type("_Worker", (_WORKER["worker_startup"].WorkerStartupMixin,), {})()
        startup._detect_npu_provider([_OPENVINO])

    assert info["selected_device"] == selected  # the exact name
    assert [name for name in ("npu", "gpu", "cpu") if info[f"is_{name}"]] == [kind]
    assert (startup.npu_available, startup.npu_present) == (available, "NPU" in devices)


def test_a_workload_can_ask_for_a_gpu_by_its_kind(monkeypatch, tmp_path):
    parallel = {"enabled": True, "embedding_device": "GPU", "chat_device": "GPU.1", "fallback_device": "CPU"}
    with _WORKER.active():
        _machine(monkeypatch, ["CPU", "GPU.0", "GPU.1"], _BY_KIND, parallel)
        manager = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path)
        manager._initialize_onnx_runtime()
        chosen = [manager._get_device_for_model_type(kind) for kind in ("embedding", "chat")]

    assert chosen == ["GPU.0", "GPU.1"]


@pytest.mark.parametrize(
    ("name", "kind"),
    [("GPU.1", "GPU"), ("DirectML", "GPU"), ("CUDA", "GPU"), ("NPU", "NPU"), ("CPU", "CPU"), (None, None)],
)
def test_the_kind_of_a_name(name, kind):
    assert _WORKER["device_kind"].device_kind(name) == kind
