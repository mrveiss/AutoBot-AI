# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""HardwareDetector sees any NVIDIA GPU, not only an RTX 4070 (#16289)."""

from unittest.mock import MagicMock, patch

import pytest

from utils.hardware_metrics import HardwarePerformanceMonitor
from utils.hardware_presence import Accelerator
from utils.performance_monitoring.hardware import HardwareDetector
from utils.performance_monitoring.monitor import PerformanceMonitor


def _available(gpus) -> bool | None:
    with patch("utils.performance_monitoring.hardware.detected_gpus", return_value=gpus):
        return HardwareDetector.check_gpu_availability()


def test_a_gpu_other_than_an_rtx_4070_is_available():
    assert _available([Accelerator("NVIDIA", "NVIDIA RTX A2000")]) is True


def test_a_gpu_of_another_vendor_is_available_too():
    assert _available([Accelerator("AMD")]) is True


def test_no_gpu_is_unavailable():
    assert _available([]) is False


def test_a_failed_detection_is_unknown_and_not_absent():
    with patch("utils.performance_monitoring.hardware.usable_npus", side_effect=RuntimeError("plugin")):
        assert HardwareDetector.check_npu_availability() is None


def test_the_other_performance_monitor_asks_the_same_detector():
    with (
        patch.object(HardwarePerformanceMonitor, "_initialize_redis"),
        patch("utils.performance_monitoring.hardware.detected_gpus", return_value=[Accelerator("AMD")]),
        patch("utils.performance_monitoring.hardware.usable_npus", return_value=[]),
    ):
        monitor = HardwarePerformanceMonitor()
    assert (monitor.gpu_available, monitor.npu_available) == (True, False)


@pytest.mark.parametrize(("detected", "exported"), [(True, [True]), (False, [False]), (None, [])])
def test_the_exported_metric_says_what_was_detected_also_without_a_measurement(detected, exported):
    monitor = object.__new__(PerformanceMonitor)
    monitor._prometheus = MagicMock()
    monitor.gpu_available = monitor.npu_available = detected

    monitor._push_gpu_metrics_to_prometheus(None)
    monitor._push_npu_metrics_to_prometheus(None)

    assert [c.args[0] for c in monitor._prometheus.set_gpu_available.call_args_list] == exported
    assert [c.args[0] for c in monitor._prometheus.set_npu_available.call_args_list] == exported
