# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.scheduler`` routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch97SchedulerWorkflowCRUD``,
``TestBatch98SchedulerQueueAndStatus`` and ``TestBatch99SchedulerFINAL``: a failing scheduler is a fixed 500
envelope (``SCHEDULER`` prefix, category ``server_error``, the handler's operation) that never carries its cause;
a refusal keeps its status (400 for an unknown priority, status, queue action or malformed variables; 404 for an
unknown workflow or template); the admin gate refuses before the scheduler is looked up; and a success answers with
the shape its response model promises. The doubles are in ``tests/_scheduler_behaviour_doubles.py``.

Not asserted: ``GET /stats`` on success. Its handler rebinds ``status`` in a ``for status in WorkflowStatus`` loop and
then spreads ``**status``, so it raises whenever the scheduler answers; only its failing-collaborator envelope is
covered here. Nothing else in the old classes names a handler that no longer exists.
"""

from __future__ import annotations

from functools import partial
from unittest.mock import AsyncMock, Mock

import pytest

from api.scheduler import WorkflowPriority
from constants.error_constants import ERR_TEMPLATE_NOT_FOUND, ERR_WORKFLOW_NOT_FOUND
from tests._behaviour_app import LEAK, assert_error_envelope
from tests._scheduler_behaviour_doubles import (
    BASE,
    QUEUE_STATUS,
    SCHEDULER_STATUS,
    STATUS,
    install_scheduler_doubles,
    scheduler_client,
)

_error = partial(assert_error_envelope, prefix="SCHEDULER")  # on every handler covered
_WORKFLOW = {"user_message": "run", "scheduled_time": "2030-01-01T00:00:00"}
_TEMPLATE = f"{BASE}/templates/schedule/tpl-1?scheduled_time=2030-01-01T00:00:00"


@pytest.fixture
def ns(monkeypatch):
    return install_scheduler_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return scheduler_client()


def _fail(*path: str, asynchronous: bool = False):
    """A breaker that makes ``ns.sched.<path>`` raise the marker text."""

    def breaker(ns) -> None:
        owner = ns.sched
        for name in path[:-1]:
            owner = getattr(owner, name)
        setattr(owner, path[-1], (AsyncMock if asynchronous else Mock)(side_effect=KeyError(LEAK)))

    return breaker


_RESCHEDULE = {"new_scheduled_time": "2030-02-01T00:00:00"}
# (operation, verb, path, request body, breaker)
_ROWS = [
    ("schedule_workflow", "post", "/schedule", _WORKFLOW, _fail("schedule_workflow")),
    ("list_scheduled_workflows", "get", "/workflows", None, _fail("list_scheduled_workflows")),
    ("get_workflow_details", "get", "/workflows/wf-1", None, _fail("get_workflow")),
    ("reschedule_workflow", "put", "/workflows/wf-1/reschedule", _RESCHEDULE, _fail("reschedule_workflow")),
    ("cancel_workflow", "delete", "/workflows/wf-1", None, _fail("cancel_workflow")),
    ("get_scheduler_status", "get", "/status", None, _fail("get_scheduler_status")),
    ("get_queue_status", "get", "/queue", None, _fail("queue", "get_queue_status")),
    ("control_queue", "post", "/queue/control", {"action": "pause"}, _fail("queue", "pause_queue")),
    ("start_scheduler", "post", "/start", None, _fail("start", asynchronous=True)),
    ("stop_scheduler", "post", "/stop", None, _fail("stop", asynchronous=True)),
    ("schedule_template_workflow", "get", _TEMPLATE.removeprefix(BASE), None, _fail("schedule_workflow")),
    ("get_scheduler_statistics", "get", "/stats", None, _fail("get_scheduler_status")),
]


def _call(client, verb: str, path: str, body):
    return getattr(client, verb)(f"{BASE}{path}", **({} if body is None else {"json": body}))


@pytest.mark.parametrize(("operation", "verb", "path", "body", "breaker"), _ROWS, ids=[r[0] for r in _ROWS])
def test_a_failing_scheduler_is_a_fixed_500_envelope_that_never_leaks(client, ns, operation, verb, path, body, breaker):
    breaker(ns)

    response = _call(client, verb, path, body)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


@pytest.mark.parametrize(("operation", "verb", "path", "body", "breaker"), _ROWS, ids=[r[0] for r in _ROWS])
def test_a_non_admin_is_refused_before_the_scheduler_is_looked_up(ns, operation, verb, path, body, breaker):
    response = _call(scheduler_client(admin=False), verb, path, body)

    assert (response.status_code, response.json()["detail"]) == (403, "Admin access required")
    assert ns.lookup.called is False


def test_scheduling_a_workflow_hands_the_scheduler_the_request_and_answers_with_its_summary(client, ns) -> None:
    response = client.post(f"{BASE}/schedule", json={**_WORKFLOW, "priority": "HIGH", "tags": ["a"], "user_id": "u"})

    assert (response.status_code, response.json()) == (
        200,
        {"success": True, "workflow_id": "wf-1", "scheduled_workflow": {"id": "wf-1", "kind": "summary"}},
    )
    internal = ns.sched.schedule_workflow.call_args.kwargs["request"]
    assert (internal.user_message, internal.priority, internal.tags, internal.user_id) == (
        "run",
        WorkflowPriority.HIGH,
        ["a"],
        "u",
    )
    ns.sched.get_workflow.assert_called_once_with("wf-1")


def test_scheduling_with_an_unknown_priority_is_a_400_and_schedules_nothing(client, ns) -> None:
    response = client.post(f"{BASE}/schedule", json={**_WORKFLOW, "priority": "bogus"})

    assert (response.status_code, response.json()["detail"]) == (400, "Invalid priority: bogus")
    assert ns.sched.schedule_workflow.called is False


def test_listing_workflows_answers_the_list_and_passes_the_filters_on(client, ns) -> None:
    response = client.get(f"{BASE}/workflows", params={"status": STATUS.name.lower(), "user_id": "u", "tags": "a, b"})

    assert (response.status_code, response.json()) == (
        200,
        {"success": True, "workflows": [{"id": "wf-1", "kind": "list"}], "total": 1},
    )
    ns.sched.list_scheduled_workflows.assert_called_once_with(status=STATUS, user_id="u", tags=["a", "b"])


def test_listing_without_filters_asks_for_everything_and_an_unknown_status_is_a_400(client, ns) -> None:
    unfiltered = client.get(f"{BASE}/workflows")
    unknown = client.get(f"{BASE}/workflows", params={"status": "bogus"})

    assert unfiltered.status_code == 200
    ns.sched.list_scheduled_workflows.assert_called_once_with(status=None, user_id=None, tags=None)
    assert (unknown.status_code, unknown.json()["detail"]) == (400, "Invalid status: bogus")


def test_workflow_details_answer_the_detail_and_an_unknown_workflow_is_a_404(client, ns) -> None:
    found = client.get(f"{BASE}/workflows/wf-1")
    ns.sched.get_workflow.return_value = None
    missing = client.get(f"{BASE}/workflows/gone")

    assert (found.status_code, found.json()) == (200, {"success": True, "workflow": {"id": "wf-1", "kind": "detail"}})
    assert (missing.status_code, missing.json()["detail"]) == (404, ERR_WORKFLOW_NOT_FOUND)


def test_rescheduling_answers_the_updated_workflow_and_passes_the_new_priority(client, ns) -> None:
    response = client.put(f"{BASE}/workflows/wf-1/reschedule", json={**_RESCHEDULE, "new_priority": "urgent"})

    assert (response.status_code, response.json()["success"], response.json()["message"]) == (
        200,
        True,
        "Workflow rescheduled successfully",
    )
    assert response.json()["workflow"] == {
        "id": "wf-1",
        "scheduled_time": "2030-01-01T00:00:00+00:00",
        "priority": "NORMAL",
        "status": STATUS.name,
        "complexity": "simple",
    }
    args = ns.sched.reschedule_workflow.call_args.args
    assert (args[0], args[2]) == ("wf-1", WorkflowPriority.URGENT)


def test_rescheduling_refuses_an_unknown_priority_with_400_and_an_unknown_workflow_with_404(client, ns) -> None:
    bad_priority = client.put(f"{BASE}/workflows/wf-1/reschedule", json={**_RESCHEDULE, "new_priority": "bogus"})
    assert (bad_priority.status_code, bad_priority.json()["detail"]) == (400, "Invalid priority: bogus")
    assert ns.sched.reschedule_workflow.called is False

    ns.sched.reschedule_workflow.return_value = False
    missing = client.put(f"{BASE}/workflows/gone/reschedule", json=_RESCHEDULE)

    assert (missing.status_code, missing.json()["detail"]) == (404, "Workflow not found or cannot be rescheduled")


def test_cancelling_confirms_the_workflow_and_an_unknown_one_is_a_404(client, ns) -> None:
    ok = client.delete(f"{BASE}/workflows/wf-1")
    ns.sched.cancel_workflow.return_value = False
    missing = client.delete(f"{BASE}/workflows/gone")

    assert (ok.status_code, ok.json()) == (
        200,
        {"success": True, "message": "Workflow cancelled successfully", "workflow_id": "wf-1"},
    )
    assert (missing.status_code, missing.json()["detail"]) == (404, "Workflow not found or cannot be cancelled")


def test_the_status_answers_what_the_scheduler_reports(client) -> None:
    response = client.get(f"{BASE}/status")

    assert (response.status_code, response.json()) == (200, {"success": True, "scheduler_status": SCHEDULER_STATUS})


def test_the_queue_answers_its_status_with_the_queued_and_running_workflows(client) -> None:
    response = client.get(f"{BASE}/queue")

    item = {"complexity": "simple", "estimated_duration_minutes": 30, "name": "nightly", "priority": "NORMAL"}
    assert (response.status_code, response.json()) == (
        200,
        {
            "success": True,
            "queue_status": QUEUE_STATUS,
            "queued_workflows": [{"id": "wf-q", **item}],
            "running_workflows": [{"id": "wf-r", **item}],
        },
    )


@pytest.mark.parametrize(
    ("body", "method", "arguments", "message"),
    [
        ({"action": "pause"}, "pause_queue", (), "Queue paused"),
        ({"action": "resume"}, "resume_queue", (), "Queue resumed"),
        ({"action": "set_max_concurrent", "value": 4}, "set_max_concurrent", (4,), "Max concurrent workflows set to 4"),
    ],
    ids=["pause", "resume", "set_max_concurrent"],
)
def test_controlling_the_queue_applies_the_action_and_answers_the_new_status(
    client, ns, body, method, arguments, message
):
    response = client.post(f"{BASE}/queue/control", json=body)

    assert (response.status_code, response.json()) == (
        200,
        {"success": True, "message": message, "queue_status": QUEUE_STATUS},
    )
    getattr(ns.sched.queue, method).assert_called_once_with(*arguments)


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"action": "set_max_concurrent"}, "value required for set_max_concurrent action"),
        ({"action": "explode"}, "Invalid action: explode"),
    ],
    ids=["missing-value", "unknown-action"],
)
def test_a_queue_control_it_cannot_apply_is_a_400_and_changes_nothing(client, ns, body, detail) -> None:
    response = client.post(f"{BASE}/queue/control", json=body)

    assert (response.status_code, response.json()["detail"]) == (400, detail)
    queue = ns.sched.queue
    assert [m.called for m in (queue.pause_queue, queue.resume_queue, queue.set_max_concurrent)] == [False] * 3


def test_starting_and_stopping_drive_the_scheduler_and_confirm(client, ns) -> None:
    started = client.post(f"{BASE}/start")
    stopped = client.post(f"{BASE}/stop")

    assert (started.status_code, started.json()) == (
        200,
        {"success": True, "message": "Workflow scheduler started", "status": SCHEDULER_STATUS},
    )
    assert (stopped.status_code, stopped.json()) == (
        200,
        {"success": True, "message": "Workflow scheduler stopped"},
    )
    ns.sched.start.assert_awaited_once_with()
    ns.sched.stop.assert_awaited_once_with()


def test_scheduling_from_a_template_builds_the_request_from_it_and_answers_its_info(client, ns) -> None:
    response = client.get(f"{_TEMPLATE}&priority=high&variables=%7B%22a%22%3A1%7D&auto_approve=true&user_id=u")

    assert (response.status_code, response.json()) == (
        200,
        {
            "success": True,
            "workflow_id": "wf-1",
            "template_info": {"template_id": "tpl-1", "template_name": "Backup", "category": "maintenance"},
            "scheduled_workflow": {
                "id": "wf-1",
                "name": "nightly",
                "scheduled_time": "2030-01-01T00:00:00+00:00",
                "priority": "NORMAL",
                "status": STATUS.name,
                "complexity": "simple",
            },
        },
    )
    internal = ns.sched.schedule_workflow.call_args.kwargs["request"]
    assert (internal.template_id, internal.variables, internal.auto_approve, internal.user_id, internal.tags) == (
        "tpl-1",
        {"a": 1},
        True,
        "u",
        ["ops"],
    )
    assert "Backup" in internal.user_message
    ns.templates.get_template.assert_called_once_with("tpl-1")


def test_scheduling_from_a_template_refuses_bad_variables_with_400_and_an_unknown_template_with_404(client, ns) -> None:
    bad_variables = client.get(f"{_TEMPLATE}&variables=not-json")
    assert (bad_variables.status_code, bad_variables.json()["detail"]) == (400, "Invalid JSON in variables parameter")
    assert ns.templates.get_template.called is False

    ns.templates.get_template.return_value = None
    missing = client.get(_TEMPLATE)

    assert (missing.status_code, missing.json()["detail"]) == (404, ERR_TEMPLATE_NOT_FOUND)
    assert ns.sched.schedule_workflow.called is False


def test_a_batch_schedules_every_workflow_it_can_and_names_the_failed_ones_without_their_cause(client, ns) -> None:
    ns.sched.schedule_workflow.side_effect = ["wf-1", KeyError(LEAK)]
    batch = [_WORKFLOW, _WORKFLOW, {**_WORKFLOW, "priority": "bogus"}]

    response = client.post(f"{BASE}/batch-schedule", json=batch)

    assert (response.status_code, response.json()) == (
        200,
        {
            "success": True,
            "scheduled_workflows": ["wf-1"],
            "errors": ["Workflow 1", "Workflow 2"],
            "total_scheduled": 1,
            "total_errors": 2,
        },
    )
    assert LEAK not in response.text
