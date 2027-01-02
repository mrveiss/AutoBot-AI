#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The workflow scheduler and queue, asserted on their own results (#23563)."""

import sys
from datetime import datetime, timedelta, timezone

import aiohttp
import pytest

from autobot_shared.ssot_config import config

sys.path.append(config.project_root)

from tests.test_helpers import live_auth_headers, live_backend_url
from workflow_scheduler import WorkflowPriority, WorkflowScheduler, WorkflowStatus, get_workflow_scheduler

workflow_scheduler = get_workflow_scheduler()


def _schedule(message: str, delta: timedelta, **kwargs) -> str:
    return workflow_scheduler.schedule_workflow(
        user_message=message, scheduled_time=datetime.now(tz=timezone.utc) + delta, **kwargs
    )


async def test_workflow_scheduling():
    """Immediate, templated and dependent workflows are each stored under their own id."""
    immediate = _schedule(
        "Test immediate workflow execution",
        timedelta(seconds=5),
        priority=WorkflowPriority.HIGH,
        auto_approve=True,
        tags=["test", "immediate"],
    )
    future = _schedule(
        "Test future workflow with template",
        timedelta(hours=1),
        priority=WorkflowPriority.NORMAL,
        template_id="network_security_scan",
        variables={"target": "192.168.1.0/24", "scan_type": "basic"},
        tags=["test", "future", "security"],
    )
    dependent = _schedule(
        "Test dependent workflow",
        timedelta(minutes=30),
        priority=WorkflowPriority.NORMAL,
        dependencies=[immediate],
        tags=["test", "dependent"],
    )
    ids = [immediate, future, dependent]
    assert len(set(ids)) == len(ids), f"scheduling returned duplicate ids: {ids}"
    for workflow_id in ids:
        assert workflow_scheduler.get_workflow(workflow_id) is not None, f"{workflow_id} was not stored"
    assert workflow_scheduler.get_workflow(immediate).priority == WorkflowPriority.HIGH
    assert workflow_scheduler.get_workflow(dependent).dependencies == [immediate]


async def test_natural_time_scheduling():
    """A time written in words is stored as a moment that far ahead."""
    workflow_id = workflow_scheduler.schedule_workflow(
        user_message="Test natural time parsing",
        scheduled_time="in 2 hours",
        priority=WorkflowPriority.LOW,
        tags=["test", "natural_time"],
    )
    stored = workflow_scheduler.get_workflow(workflow_id)
    assert stored is not None, f"{workflow_id} was not stored"
    assert stored.scheduled_time > datetime.now(tz=timezone.utc) + timedelta(hours=1)


async def test_workflow_management():
    """Listing, status and tag filters, and lookup by id agree with what was scheduled."""
    workflow_id = _schedule("Test management listing", timedelta(hours=1), tags=["test", "management"])
    everything = workflow_scheduler.list_scheduled_workflows()
    assert workflow_id in {w.id for w in everything}

    scheduled = workflow_scheduler.list_scheduled_workflows(status=WorkflowStatus.SCHEDULED)
    assert workflow_id in {w.id for w in scheduled}
    assert all(w.status == WorkflowStatus.SCHEDULED for w in scheduled)
    queued = workflow_scheduler.list_scheduled_workflows(status=WorkflowStatus.QUEUED)
    assert workflow_id not in {w.id for w in queued}

    tagged = workflow_scheduler.list_scheduled_workflows(tags=["management"])
    assert workflow_id in {w.id for w in tagged}

    retrieved = workflow_scheduler.get_workflow(workflow_id)
    assert retrieved is not None and retrieved.id == workflow_id
    assert "management" in retrieved.tags


async def test_workflow_rescheduling():
    """Rescheduling moves the time and priority; cancelling leaves the workflow in a cancelled state."""
    workflow_id = _schedule("Test workflow for rescheduling", timedelta(hours=2), tags=["test", "reschedule"])
    new_time = datetime.now(tz=timezone.utc) + timedelta(hours=3)

    assert workflow_scheduler.reschedule_workflow(workflow_id, new_time, WorkflowPriority.HIGH)
    updated = workflow_scheduler.get_workflow(workflow_id)
    assert updated.scheduled_time == new_time
    assert updated.priority == WorkflowPriority.HIGH

    assert workflow_scheduler.cancel_workflow(workflow_id)
    assert workflow_scheduler.get_workflow(workflow_id).status == WorkflowStatus.CANCELLED


async def test_queue_operations():
    """Pause, resume and the concurrency limit are each visible in the queue status that follows."""
    queue = workflow_scheduler.queue
    previous_limit = queue.get_queue_status()["max_concurrent"]
    try:
        queue.pause_queue()
        assert queue.get_queue_status()["paused"] is True
        queue.resume_queue()
        assert queue.get_queue_status()["paused"] is False
        queue.set_max_concurrent(5)
        status = queue.get_queue_status()
        assert status["max_concurrent"] == 5
        assert status["queued_workflows"] == len(queue.list_queued())
        assert status["running_workflows"] == len(queue.list_running())
    finally:
        queue.set_max_concurrent(previous_limit)


async def test_scheduler_status():
    """The status counts every scheduled workflow, one more per priority scheduled."""
    before = workflow_scheduler.get_scheduler_status()["total_scheduled"]
    for priority in WorkflowPriority:
        _schedule(
            f"Test {priority.name.lower()} priority workflow",
            timedelta(hours=4),
            priority=priority,
            tags=["test", f"priority_{priority.name.lower()}"],
        )
    status = workflow_scheduler.get_scheduler_status()
    assert status["total_scheduled"] == before + len(WorkflowPriority)
    assert isinstance(status["running"], bool)
    assert status["completed_workflows"] >= 0


async def test_persistence():
    """A scheduler built on the saved storage file loads what was saved, under the same id and priority.

    The complexity is not compared: it comes back from the file as text (#24654).
    """
    workflow_id = _schedule("Test persistence", timedelta(hours=1), priority=WorkflowPriority.URGENT)
    reloaded = WorkflowScheduler(storage_path=workflow_scheduler.storage_path).get_workflow(workflow_id)
    assert reloaded is not None, f"{workflow_id} was not loaded from the storage file"
    assert reloaded.priority == WorkflowPriority.URGENT


@pytest.mark.parametrize(
    "endpoint",
    ["/api/scheduler/status", "/api/scheduler/workflows", "/api/scheduler/queue", "/api/scheduler/stats"],
)
async def test_scheduler_api_integration(endpoint):
    """Each scheduler endpoint answers 200."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(live_backend_url() + endpoint) as response:
            assert response.status == 200, f"{endpoint} answered {response.status}"
            await response.json()
