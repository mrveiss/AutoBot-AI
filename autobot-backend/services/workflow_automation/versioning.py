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

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from services.notification_service import NotificationConfig
from services.workflow_versioning import VersionStoreUnavailable, WorkflowVersionStore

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


_WORKFLOW_LOCKS: Dict[str, asyncio.Lock] = {}
# Holders plus queued waiters per lock; eviction waits for zero, since locked() is
# briefly False while a released lock hands over to its first waiter (#20711).
_LOCK_USERS: Dict[str, int] = {}
# Workflows whose lock eviction was requested while it was in use; the last user to release drops it.
_EVICT_PENDING: set[str] = set()

# Notes the backend writes into the history itself; the version panel (WorkflowVersionHistory.vue) translates
# them, and repo_tests/workflow_version_notes_pin_test.py fails when the two sides drift apart.
INITIAL_VERSION_NOTE = "initial version"
NOTIFICATION_NOTE = "notification config updated"
RESTORED_NOTE_PREFIX = "restored from version"

# Workflows whose routing rollback was given up on: Redis may still hold a restore candidate's routing.
# In memory on purpose: per-process like the ActiveWorkflow it repairs, so a restart drops both and loses this.
_ROUTING_REPAIR: set[str] = set()

# A failed routing rollback is retried this many times before it is given up on and logged.
ROLLBACK_ATTEMPTS = 3
ROLLBACK_RETRY_DELAY_SECONDS = 0.1

RESTORE_RUNNING_CODE = "WORKFLOW_RESTORE_RUNNING"
RESTORE_FINISHED_CODE = "WORKFLOW_RESTORE_FINISHED"


class RestoreRefused(Exception):
    """The workflow's run state does not allow a restore (the route answers 409 with ``code``)."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidSnapshot(ValueError):
    """A stored version cannot be turned back into a workflow definition."""


def run_state(workflow: ActiveWorkflow) -> str:
    """``not_started``, ``running`` (started, not finished; paused counts) or ``finished``.

    Completion wins over a missing start: a plan rejected before execution is cancelled with
    ``completed_at`` set and ``started_at`` still None, and it is finished, not restorable.
    """
    if workflow.completed_at is not None:
        return "finished"
    return "not_started" if workflow.started_at is None else "running"


def definition_snapshot(workflow: ActiveWorkflow) -> Dict[str, Any]:
    """The editable definition of *workflow*, free of run progress."""
    return {
        "name": workflow.name,
        "description": workflow.description,
        "automation_mode": workflow.automation_mode.value,
        "steps": [{f: getattr(step, f) for f in _STEP_FIELDS} for step in workflow.steps],
        "notification_config": workflow._serialize_notification_config(),
    }


async def record_version(workflow: ActiveWorkflow, notes: str, definition: Dict[str, Any] | None = None) -> int | None:
    """Save a workflow definition as its next version; the one save hook (#20711).

    *definition* is a snapshot the caller captured before an await, so a concurrent edit of the
    same workflow cannot leak into this edit's version; omitted, the current definition is taken.
    Best effort, as at creation: a history write that fails is logged and never fails the edit.
    """
    try:
        snapshot = definition if definition is not None else definition_snapshot(workflow)
        return await WorkflowVersionStore().save_version(workflow.workflow_id, snapshot, notes=notes)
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
        if not isinstance(data["steps"], list):  # an empty object would otherwise rebuild as "no steps"
            raise InvalidSnapshot("version snapshot steps is not a list")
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

    Order matters: the new version is written (hidden, pending) before the live workflow changes, so a failed
    history write, or a failed durable write of the notification routing, leaves the workflow exactly
    as it was. A restore that is refused or fails after its version was written deletes that row
    again, so the history shows applied restores only (a gap in the numbering is expected).
    Runs under the workflow's lock, the same one a notification-config edit takes.
    """
    async with hold_workflow_lock(workflow.workflow_id):
        _require_restorable(workflow)
        candidate = _candidate(workflow, data)
        new_version = await _save_restore_version(workflow, candidate, from_version)
        try:
            await _commit_restore(workflow, candidate, new_version)
        except BaseException:  # incl. CancelledError: the unapplied row goes either way
            await _run_to_completion(_discard_version(workflow.workflow_id, new_version))
            raise
    logger.info("Restored workflow %s to version %d as version %d", workflow.workflow_id, from_version, new_version)
    return new_version


async def _save_restore_version(workflow: ActiveWorkflow, candidate: ActiveWorkflow, from_version: int) -> int:
    """Write the restore's history row; any outage of the history store is a ``VersionStoreUnavailable``."""
    try:
        new_version = await WorkflowVersionStore().save_version(
            workflow.workflow_id,
            definition_snapshot(candidate),
            notes=f"{RESTORED_NOTE_PREFIX} {from_version}",
            pending=True,  # hidden from history until the restore has applied
        )
    except Exception as exc:
        logger.warning("workflow_versioning: history write failed for %s", workflow.workflow_id, exc_info=True)
        raise VersionStoreUnavailable("version history is unavailable") from exc
    if new_version is None:
        raise VersionStoreUnavailable("version history is unavailable")
    return new_version


async def _run_to_completion(coro: Any) -> Any:
    """Run *coro* to its end even if this task is cancelled meanwhile, then re-raise the cancellation.

    A compensation must finish before the workflow lock is released; ``asyncio.shield`` alone lets the
    lock go while the compensation is still running.
    """
    task = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
        except Exception:
            if not cancelled:
                raise
            logger.error("workflow_versioning: a compensation failed while its caller was cancelled", exc_info=True)
            raise asyncio.CancelledError from None
    if cancelled:
        raise asyncio.CancelledError
    return result


def workflow_lock(workflow_id: str) -> asyncio.Lock:
    """The per-workflow lock serialising a restore with a notification-config edit (#20711)."""
    lock = _WORKFLOW_LOCKS.get(workflow_id)
    if lock is None:
        lock = _WORKFLOW_LOCKS[workflow_id] = asyncio.Lock()
    return lock


@asynccontextmanager
async def hold_workflow_lock(workflow_id: str) -> AsyncIterator[None]:
    """Hold the workflow's lock, counted as a user from queueing until release (#20711)."""
    _LOCK_USERS[workflow_id] = _LOCK_USERS.get(workflow_id, 0) + 1
    try:
        async with workflow_lock(workflow_id):
            yield
    finally:
        remaining = _LOCK_USERS[workflow_id] - 1
        if remaining:
            _LOCK_USERS[workflow_id] = remaining
        else:
            del _LOCK_USERS[workflow_id]
            if workflow_id in _EVICT_PENDING:
                _EVICT_PENDING.discard(workflow_id)
                _WORKFLOW_LOCKS.pop(workflow_id, None)


def evict_workflow_lock(workflow_id: str) -> None:
    """Drop the lock of a workflow removed for good; a lock held or awaited goes when its last user leaves."""
    _ROUTING_REPAIR.discard(workflow_id)
    if _LOCK_USERS.get(workflow_id, 0) == 0:
        _WORKFLOW_LOCKS.pop(workflow_id, None)
    else:
        _EVICT_PENDING.add(workflow_id)


def _require_restorable(workflow: ActiveWorkflow) -> None:
    state = run_state(workflow)
    if state != "not_started":
        message = f"workflow {workflow.workflow_id} run is {state}; a restore needs an unstarted workflow"
        raise RestoreRefused(message, _refusal_code(state))


def _refusal_code(state: str) -> str:
    """The coded 409 for a run state that is not ``not_started``."""
    return RESTORE_FINISHED_CODE if state == "finished" else RESTORE_RUNNING_CODE


async def _commit_restore(workflow: ActiveWorkflow, candidate: ActiveWorkflow, new_version: int) -> None:
    """Persist the routing, publish the history row and swap the definition in; 409 if a run started meanwhile."""
    _require_unstarted(workflow, "started a run during the restore")  # ...while the history write was in flight
    try:
        await _persist_notifications(workflow.workflow_id, candidate.notification_config)
        if run_state(workflow) != "not_started":  # ...or while the routing was persisted
            _require_unstarted(workflow, "started a run during the restore")
        await _publish_restore_version(workflow.workflow_id, new_version)
    except BaseException:  # the write may have landed even when it raised or was cancelled: put the routing back
        await _rollback_notifications(workflow)
        raise
    for field in ("name", "description", "automation_mode", "steps", "current_step_index", "notification_config"):
        setattr(workflow, field, getattr(candidate, field))


async def _publish_restore_version(workflow_id: str, version: int) -> None:
    """Make the restore's history row visible; any failure is an unavailable store, before the live commit."""
    try:
        await WorkflowVersionStore().publish_version(workflow_id, version)
    except VersionStoreUnavailable:
        raise
    except Exception as exc:
        logger.warning("workflow_versioning: could not publish version %d of %s", version, workflow_id, exc_info=True)
        raise VersionStoreUnavailable("version history is unavailable") from exc


async def hydrate_notification_config(workflow: ActiveWorkflow, load: Any) -> None:
    """Fill a missing routing from Redis under the workflow lock, after repairing a failed rollback.

    Serialised with a restore and a PUT, so a GET never installs a candidate routing that a restore is
    still deciding on, and never installs one a failed rollback left behind (#20711).
    """
    if workflow.notification_config is not None and workflow.workflow_id not in _ROUTING_REPAIR:
        return  # nothing to hydrate or repair: no lock needed
    async with hold_workflow_lock(workflow.workflow_id):
        if workflow.workflow_id in _ROUTING_REPAIR:
            await _persist_notifications(workflow.workflow_id, workflow.notification_config)
        if workflow.notification_config is None:
            workflow.notification_config = await load(workflow.workflow_id)


async def _rollback_notifications(workflow: ActiveWorkflow) -> None:
    """Re-persist the workflow's CURRENT routing, so a newer edit is never overwritten by a stale copy.

    Retried a few times and run to the end even when the restore is cancelled, so the candidate's routing
    is not left published. A rollback that still fails is logged loudly and not raised: the caller answers 409.
    """
    await _run_to_completion(_rollback_with_retries(workflow))


async def _rollback_with_retries(workflow: ActiveWorkflow) -> None:
    for attempt in range(1, ROLLBACK_ATTEMPTS + 1):
        try:
            await _persist_notifications(workflow.workflow_id, workflow.notification_config)
            return
        except Exception:
            if attempt == ROLLBACK_ATTEMPTS:
                _ROUTING_REPAIR.add(workflow.workflow_id)  # reads repair it before they hydrate from Redis
                logger.error(
                    "workflow_versioning: rollback of notification routing FAILED for %s; the restore "
                    "candidate's routing may still be stored",
                    workflow.workflow_id,
                    exc_info=True,
                )
                return
            await asyncio.sleep(ROLLBACK_RETRY_DELAY_SECONDS)


async def _discard_version(workflow_id: str, version: int) -> None:
    """Delete the history row this request wrote for a restore that never applied."""
    try:
        removed = await WorkflowVersionStore().delete_version(workflow_id, version)
    except Exception:
        removed = False
        logger.error(
            "workflow_versioning: could not delete unapplied version %d of %s", version, workflow_id, exc_info=True
        )
    if not removed:
        logger.warning(
            "workflow_versioning: pending (hidden) restore version %d of workflow %s was not deleted; "
            "it stays unlisted and leaves a numbering gap",
            version,
            workflow_id,
        )


def _require_unstarted(workflow: ActiveWorkflow, what: str) -> None:
    """Refuse the restore (409) when *workflow* has left the not-started state."""
    if run_state(workflow) != "not_started":
        raise RestoreRefused(f"workflow {workflow.workflow_id} {what}", _refusal_code(run_state(workflow)))


async def _persist_notifications(workflow_id: str, config: NotificationConfig | None) -> None:
    """Write the routing durably; any failure is an unavailable store (503), before the live commit."""
    try:
        await save_notification_config(workflow_id, config, strict=True)
        _ROUTING_REPAIR.discard(workflow_id)
    except Exception as exc:
        logger.warning("workflow_versioning: notification routing not persisted for %s", workflow_id, exc_info=True)
        raise VersionStoreUnavailable("notification routing could not be persisted") from exc
