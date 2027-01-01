# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Live step and end events of an automation workflow, on ``workflow:{id}`` (#24500).

The executor calls :meth:`WorkflowLiveProgress.announce` where a step or the workflow changes state,
whether or not a browser session is open. The event names and fields are the ones the automation
dashboard reads. A payload carries identifiers, counts and a status only: never a command, its
output, an error text or a description.

Publishing runs in the background, one event after another for each workflow, so a slow or failing
event bus neither stops nor delays a run. The state itself stays readable on the status routes.
"""

import asyncio
from functools import partial

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from events.bus import PersistStrategy, publish_event

from .models import ActiveWorkflow, WorkflowStep

logger = get_logger(__name__)


def _payload(workflow: ActiveWorkflow, event_type: str, step: WorkflowStep | None) -> dict:
    """What a subscriber of the workflow's channel is told; ``step_index`` counts from 0."""
    payload = {"workflow_id": workflow.workflow_id, "total_steps": len(workflow.steps)}
    if step is None:
        payload["status"] = event_type.rpartition("_")[2]
        return payload
    index = next((i for i, known in enumerate(workflow.steps) if known is step), None)
    payload.update(step_id=step.step_id, step_index=index, status=step.status.value)
    if event_type == "workflow_approval":  # sent for a step that will not run
        payload["approved"] = False
    return payload


class WorkflowLiveProgress:
    """Publishes workflow state changes to the live channel without making the run wait."""

    def __init__(self) -> None:
        self._tails: dict[str, asyncio.Task] = {}  # the newest publish still running, per workflow

    def announce(self, workflow: ActiveWorkflow, event_type: str, step: WorkflowStep | None = None) -> None:
        """Queue *event_type* for *workflow*, as its state is now. Never blocks the caller."""
        if event_type == "workflow_failed" and workflow.is_cancelled:
            return  # a step that fails after a cancel does not turn a cancelled workflow into a failed one
        workflow_id = workflow.workflow_id
        delivery = self._deliver(
            self._tails.get(workflow_id), workflow_id, event_type, _payload(workflow, event_type, step)
        )
        task = fire_and_forget(delivery, name=f"workflow-live-{event_type}")
        self._tails[workflow_id] = task
        task.add_done_callback(partial(self._forget, workflow_id))

    async def drain(self) -> None:
        """Wait until every queued event has been handed to the bus."""
        while self._tails:
            await asyncio.wait(list(self._tails.values()))

    def _forget(self, workflow_id: str, task: asyncio.Task) -> None:
        if self._tails.get(workflow_id) is task:
            del self._tails[workflow_id]

    async def _deliver(self, previous: asyncio.Task | None, workflow_id: str, event_type: str, payload: dict) -> None:
        if previous is not None and not previous.done():
            await asyncio.wait({previous})  # keeps the events of one workflow in order
        try:
            await publish_event(f"workflow:{workflow_id}", event_type, payload, persist=PersistStrategy.REDIS)
        except Exception as exc:
            logger.warning(
                "Live event %s of workflow %s was not published: %s", event_type, workflow_id, type(exc).__name__
            )
