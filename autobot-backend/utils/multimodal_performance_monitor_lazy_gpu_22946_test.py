# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The monitor probes CUDA on first read of ``gpu_available``, once, never in ``__init__`` (#22946)."""

from unittest.mock import patch

from utils import multimodal_performance_monitor as module
from utils.multimodal_performance_monitor import MultiModalPerformanceMonitor


def test_construction_does_not_probe_cuda_or_touch_torch():
    with patch.object(module, "cuda_available") as probe:
        monitor = MultiModalPerformanceMonitor()
    probe.assert_not_called()
    assert monitor._gpu_available is None


def test_the_first_read_probes_once_and_later_reads_reuse_it():
    monitor = MultiModalPerformanceMonitor()
    with patch.object(module, "cuda_available", return_value=False) as probe:
        assert monitor.gpu_available is False
        assert monitor.gpu_available is False
    probe.assert_called_once()


def test_the_setter_overrides_without_probing():
    monitor = MultiModalPerformanceMonitor()
    monitor.gpu_available = True
    with patch.object(module, "cuda_available") as probe:
        assert monitor.gpu_available is True
    probe.assert_not_called()


def test_a_failing_probe_reads_as_no_gpu_and_is_not_retried():
    monitor = MultiModalPerformanceMonitor()
    with patch.object(module, "cuda_available", side_effect=RuntimeError("driver")) as probe:
        assert monitor.gpu_available is False
        assert monitor.gpu_available is False
    probe.assert_called_once()
