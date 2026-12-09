# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.scheduler`` behaviour tests (#22754).

One fake workflow scheduler, patched in at the name ``api/scheduler.py`` looks it up (``get_workflow_scheduler``),
plus a fake template manager at the module the template route imports it from, so no test reaches the real
scheduler, its queue or its storage. The router's own dependency (the admin gate) is an overridden dependency.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException

from api import scheduler as scheduler_api
from api._behaviour_helpers import behaviour_client, build_app

#: Where the scheduler router is mounted in these tests.
BASE = "/api/scheduler"
WHEN = datetime(2030, 1, 1, tzinfo=timezone.utc)
STATUS = next(iter(scheduler_api.WorkflowStatus))
QUEUE_STATUS = {"queued": 1, "running": 1, "paused": False}
SCHEDULER_STATUS = {"running": True, "queued": 1}


def workflow(**overrides) -> SimpleNamespace:
    """A scheduled workflow with the attributes and response builders the routes read."""
    fields = {
        "id": "wf-1",
        "name": "nightly",
        "priority": scheduler_api.WorkflowPriority.NORMAL,
        "status": STATUS,
        "complexity": SimpleNamespace(value="simple"),
        "scheduled_time": WHEN,
        "estimated_duration_minutes": 30,
        "template_id": None,
    }
    fields.update(overrides)
    return SimpleNamespace(
        **fields,
        to_summary_response=lambda: {"id": fields["id"], "kind": "summary"},
        to_list_response=lambda: {"id": fields["id"], "kind": "list"},
        to_detail_response=lambda: {"id": fields["id"], "kind": "detail"},
    )


def _queue() -> SimpleNamespace:
    return SimpleNamespace(
        get_queue_status=Mock(return_value=QUEUE_STATUS),
        list_queued=Mock(return_value=[workflow(id="wf-q")]),
        list_running=Mock(return_value=[workflow(id="wf-r")]),
        pause_queue=Mock(),
        resume_queue=Mock(),
        set_max_concurrent=Mock(),
    )


def _scheduler() -> SimpleNamespace:
    return SimpleNamespace(
        schedule_workflow=Mock(return_value="wf-1"),
        get_workflow=Mock(return_value=workflow()),
        list_scheduled_workflows=Mock(return_value=[workflow()]),
        reschedule_workflow=Mock(return_value=True),
        cancel_workflow=Mock(return_value=True),
        get_scheduler_status=Mock(return_value=SCHEDULER_STATUS),
        start=AsyncMock(),
        stop=AsyncMock(),
        queue=_queue(),
    )


def _template() -> SimpleNamespace:
    return SimpleNamespace(
        name="Backup",
        complexity=SimpleNamespace(value="simple"),
        estimated_duration_minutes=15,
        tags=["ops"],
        category=SimpleNamespace(value="maintenance"),
    )


def install_scheduler_doubles(monkeypatch) -> SimpleNamespace:
    """Replace the scheduler lookup and the template manager; return the doubles (``lookup`` records each use)."""
    sched = _scheduler()
    templates = SimpleNamespace(get_template=Mock(return_value=_template()))
    ns = SimpleNamespace(sched=sched, templates=templates, lookup=Mock(return_value=sched))
    monkeypatch.setattr(scheduler_api, "get_workflow_scheduler", ns.lookup)
    monkeypatch.setattr("workflow_templates.workflow_template_manager", templates)
    return ns


def scheduler_client(*, admin: bool = True):
    """A client for the router; ``admin=False`` makes the admin gate refuse with a 403."""

    def refuse():
        raise HTTPException(status_code=403, detail="Admin access required")

    gate = (lambda: True) if admin else refuse
    return behaviour_client(build_app(scheduler_api.router, BASE, {scheduler_api.check_admin_permission: gate}))
