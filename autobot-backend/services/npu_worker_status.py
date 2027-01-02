# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The state of an NPU worker: its ``/health`` answer (#665, #24126), and what the pulse probe found (#24441)."""

from typing import Any, Mapping

from autobot_shared.npu_worker_report import measured_figures, reported_task_types
from autobot_shared.time_utils import now_utc
from models.npu_models import NPUWorkerStatus, WorkerStatus


def status_of_an_answer(worker_id: str, health_data: dict[str, Any]) -> NPUWorkerStatus:
    """The status of a worker that answered. The counters of the model start at 0, also for a worker that sends none."""
    figures = measured_figures(health_data)
    healthy = health_data.get("status") == "healthy"
    # "unavailable" is the client's word for a worker it could not connect to (#24446)
    down = WorkerStatus.OFFLINE if health_data.get("status") == "unavailable" else WorkerStatus.ERROR
    said = None if healthy else health_data.get("error")
    if healthy and reported_task_types(health_data) == []:
        said = "The worker takes no tasks"
    return NPUWorkerStatus(
        id=worker_id,
        status=WorkerStatus.ONLINE if healthy else down,
        current_load=int(figures["queue_depth"] or 0),
        total_tasks_completed=int(figures["inference_count"] or 0),
        total_tasks_failed=int(figures["failed_count"] or 0),
        uptime_seconds=figures["uptime_seconds"] or 0.0,
        last_heartbeat=now_utc(),
        error_message=said,
    )


def combined_status(health: NPUWorkerStatus, probe: Mapping[str, str]) -> NPUWorkerStatus:
    """The state a worker is shown and routed with, from its health status and its probe record.

    A worker its health check does not find online is shown as the check found it. One that merely answers keeps
    the state and message the probe marked it with; else it carries the probe's note on why it could not be judged.
    """
    if health.status != WorkerStatus.ONLINE:
        return health
    if probe.get("state"):  # a marked worker that cannot be probed now shows both
        message = ". ".join(text for text in (probe.get("message"), probe.get("note")) if text)
        return health.model_copy(update={"status": WorkerStatus(probe["state"]), "error_message": message})
    if probe.get("note"):
        return health.model_copy(update={"error_message": health.error_message or probe["note"]})
    return health
