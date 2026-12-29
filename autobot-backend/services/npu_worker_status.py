# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An NPU worker's ``/health`` answer as the status the worker manager keeps (#665, #24126)."""

from typing import Any

from autobot_shared.npu_worker_report import measured_figures
from autobot_shared.time_utils import now_utc
from models.npu_models import NPUWorkerStatus, WorkerStatus


def status_of_an_answer(worker_id: str, health_data: dict[str, Any]) -> NPUWorkerStatus:
    """The status of a worker that answered. The counters of the model start at 0, also for a worker that sends none."""
    figures = measured_figures(health_data)
    healthy = health_data.get("status") == "healthy"
    return NPUWorkerStatus(
        id=worker_id,
        status=WorkerStatus.ONLINE if healthy else WorkerStatus.ERROR,
        current_load=int(figures["queue_depth"] or 0),
        total_tasks_completed=int(figures["inference_count"] or 0),
        total_tasks_failed=int(figures["failed_count"] or 0),
        uptime_seconds=figures["uptime_seconds"] or 0.0,
        last_heartbeat=now_utc(),
        error_message=None if healthy else health_data.get("error"),
    )
