# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Monitoring Hardware - Local hardware detection for analytics dashboards.

Issue #729: Infrastructure monitoring moved to slm-server.
Issue #10717: Replace static stubs with real local GPU/NPU detection.

GPU and NPU status are detected on the local machine using the existing
HardwareAccelerationManager (hardware_acceleration.py), which asks
utils/hardware_presence.py, as the monitoring overview does (#22160).
Detection runs in a thread pool to avoid blocking the async event loop.

For fleet-wide infrastructure monitoring, use SLM Admin → Monitoring.
"""

import asyncio
from typing import Any, Dict

import psutil

from autobot_shared.logging_manager import get_logger
from utils.hardware_presence import npu_driver_loaded

logger = get_logger(__name__)


#: The answer when the detection itself failed: unknown, which is neither present nor absent (#22160).
_UNKNOWN = {"available": None, "error": "Detection failed"}


def _detect_gpu_sync() -> Dict[str, Any]:
    """Run GPU detection synchronously (called via asyncio.to_thread).

    ``name`` is None and ``devices`` is empty when the name of a GPU cannot be read.
    """
    try:
        from hardware_acceleration import AccelerationType, get_hardware_acceleration_manager

        mgr = get_hardware_acceleration_manager()
        if AccelerationType.GPU in mgr.detection_failed:
            return dict(_UNKNOWN)
        if not mgr.gpu_available:
            return {"available": False}
        info = mgr.available_devices[AccelerationType.GPU]
        return {"available": True, "name": info["name"], "vendor": info["vendor"], "devices": info["devices"]}
    except Exception as exc:
        logger.warning("GPU detection error: %s", exc)
        return dict(_UNKNOWN)


def _detect_npu_sync() -> Dict[str, Any]:
    """Run NPU detection synchronously (called via asyncio.to_thread).

    Available means that AutoBot can use it, through OpenVINO. ``hardware_detected`` says when the
    system has an NPU all the same.
    """
    try:
        from hardware_acceleration import AccelerationType, get_hardware_acceleration_manager

        mgr = get_hardware_acceleration_manager()
        if AccelerationType.NPU in mgr.detection_failed:
            return dict(_UNKNOWN)
        if not mgr.npu_available:
            return {"available": False, "hardware_detected": npu_driver_loaded()}
        info = mgr.available_devices[AccelerationType.NPU]
        return {
            "available": True,
            "hardware_detected": True,
            "devices": info["devices"],
            "openvino_support": info["openvino_support"],
        }
    except Exception as exc:
        logger.warning("NPU detection error: %s", exc)
        return dict(_UNKNOWN)


class LocalHardwareMonitor:
    """
    Hardware monitor providing local GPU/NPU detection for analytics dashboards.

    Issue #729: Fleet infrastructure monitoring lives in the SLM server.
    Issue #10717: get_gpu_status / get_npu_status detect real local hardware
    via HardwareAccelerationManager.

    Distinct from utils/hardware_metrics.HardwarePerformanceMonitor, which
    collects continuous perf-dashboard metrics (GPU utilisation, buffers, alerts).
    This class answers point-in-time availability queries for analytics endpoints.
    """

    async def get_system_health(self) -> Dict[str, Any]:
        """Get basic system health metrics (local machine only)."""
        try:
            cpu_percent = psutil.cpu_percent(interval=0.1)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage("/")

            return {
                "status": ("healthy" if cpu_percent < 90 and memory.percent < 90 else "degraded"),
                "cpu_usage": cpu_percent,
                "memory_usage": memory.percent,
                "disk_usage": disk.percent,
                "note": "Local metrics only. Infrastructure monitoring available in SLM Admin.",
            }
        except Exception as e:
            logger.warning("Failed to get system health: %s", e)
            return {
                "status": "unknown",
                "error": "Internal server error",
                "note": "Infrastructure monitoring available in SLM Admin.",
            }

    async def get_system_resources(self) -> Dict[str, Any]:
        """Get basic system resource metrics (local machine only)."""
        try:
            cpu_percent = psutil.cpu_percent(interval=0.1)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage("/")

            return {
                "cpu": {
                    "usage_percent": cpu_percent,
                    "cores": psutil.cpu_count(),
                },
                "memory": {
                    "total": memory.total,
                    "available": memory.available,
                    "used": memory.used,
                    "percent": memory.percent,
                },
                "disk": {
                    "total": disk.total,
                    "used": disk.used,
                    "free": disk.free,
                    "percent": disk.percent,
                },
                "note": "Local metrics only. Infrastructure monitoring available in SLM Admin.",
            }
        except Exception as e:
            logger.warning("Failed to get system resources: %s", e)
            return {"error": "Internal server error"}

    async def get_gpu_status(self) -> Dict[str, Any]:
        """Detect local GPU availability via HardwareAccelerationManager (#10717).

        Returns real detection results (available, name, vendor, devices) when a GPU
        is found. An error answers available=None, "unknown" — never raises.
        """
        try:
            return await asyncio.to_thread(_detect_gpu_sync)
        except Exception as exc:
            logger.warning("GPU status detection failed: %s", exc)
            return dict(_UNKNOWN)

    async def get_npu_status(self) -> Dict[str, Any]:
        """Detect local NPU availability via HardwareAccelerationManager (#10717).

        Returns real detection results (available, devices, openvino_support)
        when OpenVINO offers an NPU. An error answers available=None, "unknown" — never raises.
        """
        try:
            return await asyncio.to_thread(_detect_npu_sync)
        except Exception as exc:
            logger.warning("NPU status detection failed: %s", exc)
            return dict(_UNKNOWN)


# Singleton for this node's point-in-time hardware availability queries.
# Named local_hardware_monitor to distinguish from
# utils/hardware_metrics.hardware_monitor (HardwarePerformanceMonitor),
# which handles continuous perf-dashboard collection.
local_hardware_monitor = LocalHardwareMonitor()
