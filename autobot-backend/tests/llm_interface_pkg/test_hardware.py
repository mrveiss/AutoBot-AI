# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for hardware detection. Issue #1950."""

from unittest.mock import patch

from llm_shared.hardware import AccelerationDetector


class TestHardwareDetector:
    """Test that hardware detection uses real checks, not placeholders."""

    @patch("llm_shared.hardware.TORCH_AVAILABLE", False)
    def test_no_torch_no_cuda(self):
        detector = AccelerationDetector()
        detected = detector.detect_hardware()
        assert "cuda" not in detected
        assert "cpu" in detected

    @patch("llm_shared.hardware.TORCH_AVAILABLE", False)
    @patch.dict("sys.modules", {"openvino": None})
    def test_no_false_positive_openvino_without_library(self):
        """No openvino_npu/intel_arc when openvino not installed."""
        detector = AccelerationDetector()
        detected = detector.detect_hardware()
        assert "openvino_npu" not in detected
        assert "intel_arc" not in detected

    @patch("llm_shared.hardware.TORCH_AVAILABLE", True)
    @patch("llm_shared.hardware.cuda_available", return_value=True)  # detection asks the shared loader (#22946)
    def test_cuda_detected_when_available(self, _cuda):
        detector = AccelerationDetector()
        detected = detector.detect_hardware()
        assert "cuda" in detected

    def test_always_has_cpu(self):
        detector = AccelerationDetector()
        result = detector.detect_hardware()
        assert isinstance(result, set)
        assert "cpu" in result

    def test_select_backend_returns_string(self):
        detector = AccelerationDetector()
        result = detector.select_backend()
        assert isinstance(result, str)
        assert result != ""
