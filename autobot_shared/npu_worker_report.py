# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an NPU worker says about itself in ``GET /health``: the one set of names (#24126).

Both workers, the SLM and the main backend use these names. The workers cannot import this module, because neither
the Windows package nor the container has ``autobot_shared`` on its disk. They repeat the names they send, and
``npu_worker_report_24126_test.py`` of the main backend compares them with this list.

A worker puts a figure under ``measured`` only when it counted or timed it. What it cannot measure it leaves out, and
a reader finds it absent here: never 0, and never an estimate.
"""

import math
from typing import Any, Mapping

#: The block of the answer that holds the figures. Older workers put made-up figures under other names.
MEASURED = "measured"
#: What the worker's inference runs on, as the worker names it ("NPU", "GPU", "CUDA", "CPU", ...).
DEVICE = "device"
#: The names of the models that are loaded now.
LOADED_MODELS = "loaded_models"
#: Whether the worker found an NPU when it listed the devices; null when it could not list them. ``npu_available`` is an
#: older name with another meaning: the Windows worker sets it for a GPU too, and both send false after a failed search.
NPU_PRESENT = "npu_present"
#: The kinds of task the worker takes. An empty list says it takes none; an older worker sends no list.
TASK_TYPES = "task_types"

#: Every figure a worker may report. The unit is part of the name.
FIGURES = (
    "inference_count",  # requests answered since the start; one answered by a simulation does not count
    "failed_count",  # requests that failed since the start
    "queue_depth",  # requests taken and not yet answered
    "average_inference_time_ms",  # of the requests in inference_count
    "throughput_rps",
    "uptime_seconds",
    "utilization_percent",
    "temperature_c",
    "power_usage_w",
    "memory_used_mb",
    "memory_total_mb",
    "cache_hits",
    "cache_misses",
    "power_efficiency",
    "acceleration_ratio",
)
#: The one measured value that is a word and not a number.
THERMAL_STATE = "thermal_state"


def _is_figure(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _measured_block(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    block = answer.get(MEASURED)
    return block if isinstance(block, Mapping) else {}


def measured_figures(answer: Mapping[str, Any]) -> dict[str, float | None]:
    """Every name of ``FIGURES`` with the number the worker measured, or None for one it did not report."""
    block = _measured_block(answer)
    return {name: block[name] if _is_figure(block.get(name)) else None for name in FIGURES}


def thermal_state(answer: Mapping[str, Any]) -> str | None:
    """The thermal state the worker measured, or None."""
    state = _measured_block(answer).get(THERMAL_STATE)
    return state if isinstance(state, str) else None


def reported_loaded_models(answer: Mapping[str, Any]) -> list[str]:
    """The names of the loaded models; none for a worker that reports only how many there are."""
    names = answer.get(LOADED_MODELS)
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []


def reported_task_types(answer: Mapping[str, Any]) -> list[str] | None:
    """The kinds of task the worker lists; empty when it takes none, and None when it sends no list (older worker)."""
    names = answer.get(TASK_TYPES)
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else None


def device(answer: Mapping[str, Any]) -> str | None:
    """What the worker's inference runs on, or None when it does not say."""
    name = answer.get(DEVICE)
    return name if isinstance(name, str) and name else None


def has_npu(answer: Mapping[str, Any]) -> bool | None:
    """Whether the worker has an NPU, or None when it did not find out or is too old to say."""
    present = answer.get(NPU_PRESENT)
    return present if isinstance(present, bool) else None
