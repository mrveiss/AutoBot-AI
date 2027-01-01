# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the ``api.workflow`` read routes answer for a stored workflow.

The stored ``current_step`` is a 0-based index. Every HTTP answer and the failure event carry the 1-based step number,
as the workflow-automation API does (#22457); the conversion happens here only.
"""

from type_defs.common import Metadata


def step_number(workflow: Metadata) -> int:
    """The 1-based step the workflow is on, never past ``len(steps)`` (``ActiveWorkflow.current_step_number``)."""
    return max(0, min(workflow.get("current_step", 0) + 1, len(workflow.get("steps", []))))


def _started_at(workflow: Metadata) -> str | None:
    """When the first step started; ``None`` before the run begins."""
    return next((step["started_at"] for step in workflow.get("steps", []) if step.get("started_at")), None)


def workflow_summary(workflow_id: str, workflow: Metadata) -> Metadata:
    """One row of ``GET /workflows``."""
    return {
        "workflow_id": workflow_id,
        "user_message": workflow.get("user_message", ""),
        "classification": workflow.get("classification", "unknown"),
        "total_steps": len(workflow.get("steps", [])),
        "current_step": step_number(workflow),
        "status": workflow.get("status", "unknown"),
        "started_at": _started_at(workflow),
        "completed_at": workflow.get("completed_at"),
        "created_at": workflow.get("created_at", ""),
        "estimated_duration": workflow.get("estimated_duration", "unknown"),
        "agents_involved": workflow.get("agents_involved", []),
    }


def workflow_detail(workflow: Metadata) -> Metadata:
    """The ``workflow`` object of ``GET /workflow/{id}``: a copy of the stored one, its step made 1-based."""
    return {**workflow, "current_step": step_number(workflow), "started_at": _started_at(workflow)}


def workflow_status(workflow_id: str, workflow: Metadata) -> Metadata:
    """The answer of ``GET /workflow/{id}/status``."""
    index = workflow.get("current_step", 0)
    steps = workflow.get("steps", [])
    return {
        "success": True,
        "workflow_id": workflow_id,
        "status": workflow.get("status", "unknown"),
        "current_step": step_number(workflow),
        "total_steps": len(steps),
        "progress": index / len(steps) if steps else 0.0,
        "current_step_info": steps[index] if index < len(steps) else None,
        "estimated_remaining": workflow.get("estimated_remaining", "unknown"),
    }
