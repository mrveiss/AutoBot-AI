# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which GPUs and NPUs this host has (#22160).

The one answer behind the monitoring overview (both performance monitors) and the hardware
routes, so that they cannot disagree. Only what was detected is named: a device whose name
cannot be read has the name None, never a made-up one.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable, List, NamedTuple

from autobot_shared.gpu_telemetry import (
    AMD_GPU,
    NODE_QUERY_FIELDS,
    NVIDIA_GPU,
    probe_gpus,
    query_nvidia_gpus,
    sysfs_gpu_vendors,
    sysfs_pci_vendors,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)

_VENDOR_NAMES = {NVIDIA_GPU: "NVIDIA", AMD_GPU: "AMD"}
_INTEL = "Intel"
_INTEL_PCI_VENDOR = "0x8086"
# Under WSL the GPUs of the computer are behind this device; sysfs does not show them.
_WSL_GPU_DEVICE = Path("/dev/dxg")


class Accelerator(NamedTuple):
    """One detected device; None for what could not be read."""

    vendor: str
    name: str | None = None
    memory_total_mb: float | None = None

    @property
    def label(self) -> str | None:
        """Name and memory as people read them, or None without a name."""
        if not self.name or not self.memory_total_mb:
            return self.name or None
        return f"{self.name} ({self.memory_total_mb:.0f}MB)"


def _gpu_could_be_hidden() -> bool:
    """Whether finding no GPU proves nothing: nvidia-smi is there but fails, or this is WSL."""
    if shutil.which("nvidia-smi") and query_nvidia_gpus(NODE_QUERY_FIELDS) != []:
        return True  # no answer, or one now that it did not give in time before
    return _WSL_GPU_DEVICE.exists()


def detected_gpus() -> List[Accelerator]:
    """Every NVIDIA, AMD and Intel GPU that this host has a driver for.

    Not the display adapter of a virtual machine: it cannot run a model. A container sees the
    cards of its host. Raises when none was found although there could be one.
    """
    found = [Accelerator(_VENDOR_NAMES[d["device_type"]], d["name"], d["memory_total_mb"]) for d in probe_gpus()]
    found += [Accelerator(_INTEL) for vendor in sysfs_gpu_vendors() if vendor == _INTEL_PCI_VENDOR]
    if not found and _gpu_could_be_hidden():
        raise RuntimeError("no GPU answered, and this host cannot tell whether it has one")
    return found


def usable_npus() -> List[Accelerator]:
    """The NPUs that OpenVINO offers, which is the only way AutoBot can use one."""
    try:
        from openvino import Core  # openvino.runtime is gone since 2026.0
    except ImportError:
        logger.debug("OpenVINO not available for NPU detection")
        return []
    core = Core()
    ids = [device for device in core.available_devices if "NPU" in device]
    return [Accelerator(_INTEL, str(core.get_property(device, "FULL_DEVICE_NAME")) or None) for device in ids]


def npu_driver_loaded(accel_root: Path = Path("/sys/class/accel")) -> bool:
    """Whether the system has an Intel NPU with its driver, also when OpenVINO cannot use it."""
    return _INTEL_PCI_VENDOR in sysfs_pci_vendors(accel_root, "accel")


def present(detect: Callable[[], List[Accelerator]]) -> bool | None:
    """Whether *detect* finds a device. None when it failed: that is "unknown", not "absent"."""
    try:
        return bool(detect())
    except Exception as exc:
        logger.warning("Hardware detection failed: %s", describe_failure(exc))
        return None
