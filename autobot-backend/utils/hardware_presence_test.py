# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The hardware routes and the overview name what is there, say "unknown" when they cannot tell, and agree (#22160)."""

import sys
from types import ModuleType
from unittest.mock import patch

import pytest

import hardware_acceleration
from api.monitoring_hardware import _detect_gpu_sync, _detect_npu_sync
from autobot_shared.gpu_telemetry import AMD_GPU, NVIDIA_GPU
from utils import hardware_presence
from utils.hardware_presence import npu_driver_loaded
from utils.performance_monitoring.hardware import HardwareDetector


def _device(device_type, name=None, memory=None):
    return {"device_type": device_type, "name": name, "memory_total_mb": memory}


@pytest.fixture
def host(monkeypatch, tmp_path):
    """Set what this host has; without arguments it has nothing."""

    def _set(gpus=(), sysfs=(), npus=None, npu_driver=False, smi=False, smi_rows=None, wsl=False):
        monkeypatch.setattr(hardware_presence, "probe_gpus", lambda: list(gpus))
        monkeypatch.setattr(hardware_presence, "sysfs_gpu_vendors", lambda: list(sysfs))
        monkeypatch.setattr("api.monitoring_hardware.npu_driver_loaded", lambda: npu_driver)
        monkeypatch.setattr(hardware_presence.shutil, "which", lambda _tool: "/usr/bin/nvidia-smi" if smi else None)
        monkeypatch.setattr(hardware_presence, "query_nvidia_gpus", lambda _fields: smi_rows)
        monkeypatch.setattr(hardware_presence, "_WSL_GPU_DEVICE", tmp_path if wsl else tmp_path / "absent")
        openvino = None
        if npus is not None:
            openvino = ModuleType("openvino")
            openvino.Core = lambda: npus
        monkeypatch.setitem(sys.modules, "openvino", openvino)
        monkeypatch.setitem(sys.modules, "openvino.runtime", None)  # as since OpenVINO 2026.0

    return _set


class _Core:
    available_devices = ["CPU", "NPU"]

    def get_property(self, device, key):
        assert (device, key) == ("NPU", "FULL_DEVICE_NAME")
        return "Intel(R) AI Boost"


class _BrokenCore:
    @property
    def available_devices(self):
        raise RuntimeError("plugin could not be loaded")


def _routes_and_overview():
    """What `hardware/gpu`, `hardware/npu` and the overview's two flags say, from a fresh detection."""
    manager = hardware_acceleration.HardwareAccelerationManager()
    with patch.object(hardware_acceleration, "get_hardware_acceleration_manager", return_value=manager):
        gpu, npu = _detect_gpu_sync(), _detect_npu_sync()
    overview = (HardwareDetector.check_gpu_availability(), HardwareDetector.check_npu_availability())
    assert (gpu["available"], npu["available"]) == overview
    return gpu, npu


def test_a_host_without_devices_reports_them_absent(host):
    host()
    assert _routes_and_overview() == ({"available": False}, {"available": False, "hardware_detected": False})


def test_a_measured_gpu_is_named_with_its_vendor(host):
    host(gpus=[_device(NVIDIA_GPU, "NVIDIA RTX A2000", 8188.0)])
    gpu, _ = _routes_and_overview()
    assert gpu == {
        "available": True,
        "name": "NVIDIA RTX A2000",
        "vendor": "NVIDIA",
        "devices": ["NVIDIA RTX A2000 (8188MB)"],
    }


@pytest.mark.parametrize(
    ("found", "vendor"),
    [({"gpus": [_device(AMD_GPU)], "sysfs": ["0x1002"]}, "AMD"), ({"sysfs": ["0x8086"]}, "Intel")],
)
def test_a_gpu_whose_name_cannot_be_read_gets_no_made_up_one(host, found, vendor):
    host(**found)
    gpu, _ = _routes_and_overview()
    assert gpu == {"available": True, "name": None, "vendor": vendor, "devices": []}


def test_the_display_adapter_of_a_virtual_machine_is_not_a_gpu(host):
    host(sysfs=["0x1234", "0x1af4", "0x1414"])
    gpu, _ = _routes_and_overview()
    assert gpu == {"available": False}


def test_an_npu_that_openvino_offers_is_named(host):
    host(npus=_Core())
    _, npu = _routes_and_overview()
    assert npu == {
        "available": True,
        "hardware_detected": True,
        "devices": ["Intel(R) AI Boost"],
        "openvino_support": True,
    }


def test_an_npu_that_cannot_be_used_is_detected_but_not_available(host):
    host(npu_driver=True)
    _, npu = _routes_and_overview()
    assert npu == {"available": False, "hardware_detected": True}


def test_a_failed_detection_is_unknown_and_leaves_the_other_kind_alone(host):
    host(gpus=[_device(NVIDIA_GPU, "NVIDIA RTX A2000", 8188.0)], npus=_BrokenCore())
    gpu, npu = _routes_and_overview()
    assert gpu["available"] is True
    assert npu == {"available": None, "error": "Detection failed"}


@pytest.mark.parametrize("hidden", [{"smi": True}, {"smi": True, "smi_rows": [{"name": "late"}]}, {"wsl": True}])
def test_no_gpu_found_is_unknown_when_the_host_cannot_tell(host, hidden):
    host(**hidden)
    gpu, _ = _routes_and_overview()
    assert gpu == {"available": None, "error": "Detection failed"}


def test_no_gpu_found_is_absent_when_nvidia_smi_says_so(host):
    host(smi=True, smi_rows=[])
    gpu, _ = _routes_and_overview()
    assert gpu == {"available": False}


def test_an_intel_gpu_is_found_although_nvidia_smi_fails(host):
    host(sysfs=["0x8086"], smi=True)
    gpu, _ = _routes_and_overview()
    assert (gpu["available"], gpu["vendor"]) == (True, "Intel")


@pytest.mark.parametrize(("vendor", "loaded"), [("0x8086", True), ("0x1da3", False)])
def test_only_an_intel_accelerator_counts_as_an_npu(tmp_path, vendor, loaded):
    (tmp_path / "accel0" / "device").mkdir(parents=True)
    (tmp_path / "accel0" / "device" / "vendor").write_text(vendor + "\n", encoding="utf-8")
    assert npu_driver_loaded(tmp_path) is loaded


def test_a_system_without_accelerators_has_no_npu_driver(tmp_path):
    assert npu_driver_loaded(tmp_path / "absent") is False
