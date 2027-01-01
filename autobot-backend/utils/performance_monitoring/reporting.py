# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What both performance monitors do with a collected sample: store it and summarise it (#24526)."""

import asyncio
import json
import time
from dataclasses import asdict
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def persist_metrics(redis_client: Any, metrics: Dict[str, Any], retention_seconds: int) -> None:
    """Append each category's sample to its ``performance_metrics:<category>`` sorted set, off the loop."""
    if not redis_client:
        return

    def _write() -> None:
        timestamp = time.time()
        pipe = redis_client.pipeline()
        for category, metric_data in metrics.items():
            if metric_data:
                key = f"performance_metrics:{category}"
                value = json.dumps(
                    (asdict(metric_data) if hasattr(metric_data, "__dict__") else metric_data),
                    default=str,
                )
                pipe.zadd(key, {value: timestamp})
                pipe.expire(key, retention_seconds)
        pipe.execute()

    try:
        await asyncio.to_thread(_write)
    except Exception as e:
        logger.error("Error persisting metrics to Redis: %s", e)


def summarize_metrics(metrics: Dict[str, Any]) -> str:
    """One log line from a collected sample; a figure nobody measured is left out."""
    parts = []

    if metrics.get("gpu"):
        gpu = metrics["gpu"]
        parts.append(f"GPU: {gpu['utilization_percent']:.0f}% util, {gpu['temperature_celsius']}°C")

    ratio = (metrics.get("npu") or {}).get("acceleration_ratio")
    if ratio is not None:
        parts.append(f"NPU: {ratio:.1f}x speedup")

    if metrics.get("system"):
        system = metrics["system"]
        parts.append(f"CPU: {system['cpu_usage_percent']:.0f}%, MEM: {system['memory_usage_percent']:.0f}%")
        parts.append(f"Load: {system['cpu_load_1m']:.1f}")

    if metrics.get("services"):
        healthy = sum(1 for s in metrics["services"] if s["status"] == "healthy")
        parts.append(f"Services: {healthy}/{len(metrics['services'])} healthy")

    return " | ".join(parts)
