# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An NPU worker's ``/health`` answer as the SLM's NPU schemas (#24126).

``autobot_shared/npu_worker_report.py`` has the names a worker sends. A figure it left out is None here, and a sum or
an average counts only the workers that reported the figure.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.npu_worker_report import (
    device,
    has_npu,
    measured_figures,
    reported_loaded_models,
    reported_task_types,
)
from models.npu_schemas import NPUCapabilities, NPUDeviceType, NPUFleetMetricsResponse, NPUWorkerMetrics

_MB_PER_GB = 1024
#: The devices whose name tells the maker. Any other name goes to the pages as the worker sent it.
_DEVICE_TYPES = {"NPU": NPUDeviceType.INTEL_NPU.value, "CUDA": NPUDeviceType.NVIDIA_GPU.value}


def _gigabytes(megabytes: float | None) -> float | None:
    return None if megabytes is None else megabytes / _MB_PER_GB


def _whole(figure: float | None) -> int | None:
    return None if figure is None else int(figure)


def detected_worker(answer: Dict[str, Any]) -> Dict[str, Any]:
    """What detection keeps about a worker that answered, in the form stored on its node."""
    figures = measured_figures(answer)
    name = device(answer)
    models = reported_loaded_models(answer)
    capabilities = NPUCapabilities(
        models=models,
        memory_gb=_gigabytes(figures["memory_total_mb"]),
        device_type=_DEVICE_TYPES.get(name, name) if name else NPUDeviceType.UNKNOWN.value,
        npu_available=has_npu(answer),
        utilization=figures["utilization_percent"],
        task_types=reported_task_types(answer),
    )
    return {
        "capabilities": capabilities.model_dump(),
        "loaded_models": models,
        "queue_depth": _whole(figures["queue_depth"]),
    }


def worker_metrics(node_id: str, answer: Dict[str, Any] | None) -> NPUWorkerMetrics:
    """The figures a worker measured; all of them are None when it did not answer."""
    if answer is None:
        return NPUWorkerMetrics(node_id=node_id, online=False)
    figures = measured_figures(answer)
    return NPUWorkerMetrics(
        node_id=node_id,
        online=True,
        utilization=figures["utilization_percent"],
        temperature_celsius=figures["temperature_c"],
        inference_count=_whole(figures["inference_count"]),
        avg_latency_ms=figures["average_inference_time_ms"],
        throughput_rps=figures["throughput_rps"],
        queue_depth=_whole(figures["queue_depth"]),
        memory_used_gb=_gigabytes(figures["memory_used_mb"]),
        memory_total_gb=_gigabytes(figures["memory_total_mb"]),
        uptime_seconds=_whole(figures["uptime_seconds"]),
        error_count=_whole(figures["failed_count"]),
        timestamp=datetime.now(timezone.utc),
    )


def _reported(workers: List[NPUWorkerMetrics], name: str) -> List[float]:
    return [value for worker in workers if (value := getattr(worker, name)) is not None]


def _total(workers: List[NPUWorkerMetrics], name: str, digits: int | None = None) -> float | None:
    reported = _reported(workers, name)
    return round(sum(reported), digits) if reported else None


def _average(workers: List[NPUWorkerMetrics], name: str, digits: int) -> float | None:
    reported = _reported(workers, name)
    return round(sum(reported) / len(reported), digits) if reported else None


def fleet_metrics(workers: List[NPUWorkerMetrics]) -> NPUFleetMetricsResponse:
    """The fleet's sums and averages over the workers that reported each figure."""
    return NPUFleetMetricsResponse(
        total_nodes=len(workers),
        online_nodes=sum(worker.online for worker in workers),
        total_inference_count=_total(workers, "inference_count"),
        avg_utilization=_average(workers, "utilization", 1),
        avg_latency_ms=_average(workers, "avg_latency_ms", 2),
        total_throughput_rps=_total(workers, "throughput_rps", 2),
        total_queue_depth=_total(workers, "queue_depth"),
        node_metrics=workers,
    )
