# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hardware Detection Module

Contains hardware detection utilities for GPU, NPU, and environment detection.

Extracted from performance_monitor.py as part of Issue #381 refactoring.
"""

from autobot_shared.logging_manager import get_logger
from utils.hardware_presence import detected_gpus, present, usable_npus

logger = get_logger(__name__)


class HardwareDetector:
    """Hardware detection utilities for performance monitoring."""

    @staticmethod
    def check_gpu_availability() -> bool | None:
        """Whether this host has a GPU, by the same detection as the hardware routes (#22160); None is unknown."""
        return present(detected_gpus)

    @staticmethod
    def check_npu_availability() -> bool | None:
        """Whether this host has an NPU that can be used, by the same detection as the hardware routes."""
        return present(usable_npus)

    @staticmethod
    def check_wsl_environment() -> bool:
        """Check if running in WSL environment."""
        try:
            with open("/proc/version", "r", encoding="utf-8") as f:
                version_info = f.read()
                return "WSL" in version_info or "Microsoft" in version_info
        except Exception:
            return False
