# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one mapping of an NPU worker's /stats answer to the NPUMetrics figures (#24111)."""

import math
from typing import Any, Dict


def _figure(stats: Dict[str, Any], name: str) -> float | int | None:
    """The number reported under *name*, or None: a figure nobody measured has no default."""
    value = stats.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def npu_metric_fields(stats: Dict[str, Any]) -> Dict[str, Any]:
    """The worker's figures as NPUMetrics fields; {} (it did not answer) gives None for each of them."""
    thermal_state = stats.get("thermal_state")
    return {
        "utilization_percent": _figure(stats, "utilization_percent"),
        "inference_count": _figure(stats, "inference_count"),
        "average_inference_time_ms": _figure(stats, "avg_inference_time_ms"),
        "model_cache_hits": _figure(stats, "cache_hits"),
        "model_cache_misses": _figure(stats, "cache_misses"),
        "thermal_state": thermal_state if isinstance(thermal_state, str) else None,
        "power_efficiency_rating": _figure(stats, "power_efficiency"),
        "acceleration_ratio": _figure(stats, "acceleration_ratio"),
    }
