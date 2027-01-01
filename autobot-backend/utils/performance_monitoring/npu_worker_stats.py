# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one mapping of an NPU worker's /health answer to the NPUMetrics figures (#24111)."""

from typing import Any, Dict

from autobot_shared.npu_worker_report import measured_figures, thermal_state


def npu_metric_fields(answer: Dict[str, Any]) -> Dict[str, Any]:
    """The worker's figures as NPUMetrics fields; {} (it did not answer) gives None for each of them."""
    figures = measured_figures(answer)
    return {
        "utilization_percent": figures["utilization_percent"],
        "inference_count": figures["inference_count"],
        "average_inference_time_ms": figures["average_inference_time_ms"],
        "model_cache_hits": figures["cache_hits"],
        "model_cache_misses": figures["cache_misses"],
        "thermal_state": thermal_state(answer),
        "power_efficiency_rating": figures["power_efficiency"],
        "acceleration_ratio": figures["acceleration_ratio"],
    }
