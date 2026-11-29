# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow definition snapshots: the one place a workflow version is recorded and restored (#20711).

``WorkflowVersionStore`` (services/workflow_versioning.py) keeps the history. This module decides
*what* a version contains and *when* one is written, so no route or manager method builds its own
snapshot:

* ``record_version`` is the single save hook. Creation and every edit of a stored workflow call it.
* ``restore_definition`` applies an old snapshot to the live workflow and records it as a NEW
  version, so history stays append-only: restoring v2 when v5 exists yields v6 equal to v2.
* A snapshot holds the *definition* (name, description, mode, steps, notification routing) and
  never run progress, so two versions differ only where a person changed something.

Restore while a run is in progress is refused (``RestoreRefused``, mapped to 409 by the route):
swapping the step list under an executing workflow would run a command the operator never approved
at that position. A finished workflow is refused too, since its step results belong to the old
definition.
"""

from dataclasses import replace
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from services.notification_service import NotificationConfig
from services.workflow_versioning import WorkflowVersionStore

from .models import ActiveWorkflow, AutomationMode, WorkflowStep
from .persistence import save_notification_config

logger = get_logger(__name__)

_STEP_FIELDS = (
    "step_id",
    "command",
    "description",
    "explanation",
    "requires_confirmation",
    "risk_level",
    "estimated_duration",
    "dependencies",
    "timeout_seconds",
    "step_type",
    "step_config",
)


RESTORE_RUNNING_CODE = "WORKFLOW_RESTORE_RUNNING"
RESTORE_FINISHED_CODE = "WORKFLOW_RESTORE_FINISHED"


class RestoreRefused(Exception):
    """The workflow's run state does not allow a restore (the route answers 409 with ``code``)."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidSnapshot(ValueError):
    """A stored version cannot be turned back into a workflow definition."""


class VersionStoreUnavailable(Exception):
    """The version history could not be written (the route answers 503)."""


def run_state(workflow: ActiveWorkflow) -> str:
    """``not_started``, ``running`` (started, not finished; paused counts) or ``finished``."""
    if workflow.started_at is None:
        return "not_started"
    return "finished" if workflow.completed_at is not None else "running"


def definition_snapshot(workflow: ActiveWorkflow) -> Dict[str, Any]:
    """The editable definition of *workflow*, free of run progress."""
    return {
        "name": workflow.name,
        "description": workflow.description,
        "automation_mode": workflow.automation_mode.value,
        "steps": [{f: getattr(step, f) for f in _STEP_FIELDS} for step in workflow.steps],
        "notification_config": workflow._serialize_notification_config(),
    }


async def record_version(workflow: ActiveWorkflow, notes: str) -> int | None:
    """Save the workflow's current definition as its next version; the one save hook (#20711).

    Best effort, as at creation: a history write that fails is logged and never fails the edit.
    """
    try:
        return await WorkflowVersionStore().save_version(
            workflow.workflow_id, definition_snapshot(workflow), notes=notes
        )
    except Exception:
        logger.warning("workflow_versioning: could not record version for %s", workflow.workflow_id, exc_info=True)
        return None


def _step_from_snapshot(raw: Dict[str, Any]) -> WorkflowStep:
    """Rebuild a step; snapshots written at creation before #20711 hold fewer fields."""
    try:
        kwargs = {f: raw[f] for f in _STEP_FIELDS if f in raw}
        return WorkflowStep(**{"step_id": raw["step_id"], "command": raw["command"], "description": "", **kwargs})
    except (KeyError, TypeError) as exc:
        raise InvalidSnapshot(f"step snapshot is incomplete: {exc}") from exc


def _candidate(workflow: ActiveWorkflow, data: Dict[str, Any]) -> ActiveWorkflow:
    """A copy of *workflow* carrying the definition in *data*; the live workflow is untouched."""
    try:
        steps: List[WorkflowStep] = [_step_from_snapshot(s) for s in data["steps"]]
        notif = data.get("notification_config")
        return replace(
            workflow,
            name=data["name"],
            description=data.get("description", ""),
            automation_mode=AutomationMode(data.get("automation_mode", workflow.automation_mode.value)),
            steps=steps,
            current_step_index=0,
            notification_config=NotificationConfig(**notif) if notif else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, InvalidSnapshot):
            raise
        raise InvalidSnapshot(f"version snapshot is not a workflow definition: {exc}") from exc


async def restore_definition(workflow: ActiveWorkflow, data: Dict[str, Any], from_version: int) -> int:
    """Apply snapshot *data* to *workflow* and record it as a new version; returns that version.

    Order matters: the new version is written before the live workflow changes, so a failed
    history write leaves the workflow exactly as it was. A version written before the post-write
    re-check fails stays in the append-only history; it is just never applied to the workflow.
    """
    state = run_state(workflow)
    if state != "not_started":
        code = RESTORE_FINISHED_CODE if state == "finished" else RESTORE_RUNNING_CODE
        message = f"workflow {workflow.workflow_id} run is {state}; a restore needs an unstarted workflow"
        raise RestoreRefused(message, code)
    candidate = _candidate(workflow, data)
    new_version = await WorkflowVersionStore().save_version(
        workflow.workflow_id, definition_snapshot(candidate), notes=f"restored from version {from_version}"
    )
    if new_version is None:
        raise VersionStoreUnavailable("version history is unavailable")
    if run_state(workflow) != "not_started":  # a run started while the history write was in flight
        raise RestoreRefused(f"workflow {workflow.workflow_id} started a run during the restore", RESTORE_RUNNING_CODE)
    for field in ("name", "description", "automation_mode", "steps", "current_step_index", "notification_config"):
        setattr(workflow, field, getattr(candidate, field))
    await save_notification_config(workflow.workflow_id, workflow.notification_config)
    logger.info("Restored workflow %s to version %d as version %d", workflow.workflow_id, from_version, new_version)
    return new_version
