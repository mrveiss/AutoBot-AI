# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.workflow`` endpoints (#22754).

Replaces the ``inspect.getsource`` string assertions that ``TestBatch31`` to ``TestBatch34`` (list, details,
status, approve, cancel, pending approvals, execute) made about ``api.workflow``. The contract judged here is
what a caller sees: the success shape, the status of each refusal (admin gate 403, unknown workflow 404, no
pending approval 404, no orchestrator 422, failed execution 500), the side effects on the in-memory workflow
store and the pending approvals, and the ``@with_error_handling`` envelope (``WORKFLOW`` prefix, category
``server_error``) when a dependency raises, which never echoes the internal exception.

The workflow store, the approval futures, the Redis-backed state machine, the event bus, the metrics sink and the
complex-workflow delegate are doubles patched at the names ``api/workflow.py`` uses; authentication is overridden.
"""

from __future__ import annotations

import asyncio
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import workflow as workflow_api
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_WF = "/api/workflow"
_NOT_FOUND = {"detail": "Workflow not found"}
_USER = {"username": "alice", "role": "admin"}
_APPROVAL = {"workflow_id": "wf-1", "step_id": "s1", "approved": True, "timestamp": 1.0}
_error = partial(assert_error_envelope, prefix="WORKFLOW")  # error_code_prefix="WORKFLOW" on every handler covered


class _Boom(dict):
    """A workflow store whose every lookup raises, to drive the boundary's 500 envelope."""

    def __contains__(self, _key) -> bool:
        raise RuntimeError(LEAK)

    def items(self):
        raise RuntimeError(LEAK)


class _Pending:
    """Stands in for an approval ``asyncio.Future``: records what the endpoint did to it."""

    def __init__(self) -> None:
        self.result, self.cancelled = None, False

    def done(self) -> bool:
        return self.result is not None or self.cancelled

    def set_result(self, value) -> None:
        self.result = value

    def cancel(self) -> None:
        self.cancelled = True


@pytest.fixture
def store(monkeypatch) -> SimpleNamespace:
    """Empty workflow and approval stores, fresh locks, and doubles for every outside collaborator."""
    state = SimpleNamespace(
        active={},
        pending={},
        machine=SimpleNamespace(list_active=AsyncMock(return_value=[])),
        publish=AsyncMock(),
        metrics=MagicMock(),
        complex=AsyncMock(),
    )
    monkeypatch.setattr(workflow_api, "active_workflows", state.active)
    monkeypatch.setattr(workflow_api, "pending_approvals", state.pending)
    monkeypatch.setattr(workflow_api, "_workflows_lock", asyncio.Lock())
    monkeypatch.setattr(workflow_api, "_approvals_lock", asyncio.Lock())
    monkeypatch.setattr(workflow_api, "get_workflow_state_machine", lambda: state.machine)
    monkeypatch.setattr(workflow_api, "publish_event", state.publish)
    monkeypatch.setattr(workflow_api, "prometheus_metrics", state.metrics)
    monkeypatch.setattr(workflow_api, "_execute_complex_workflow", state.complex)
    monkeypatch.setattr(workflow_api, "caller_id", lambda _user: "owner-1")
    return state


@pytest.fixture
def app(store):
    overrides = {workflow_api.check_admin_permission: lambda: True, workflow_api.get_current_user: lambda: _USER}
    application = build_app(workflow_api.router, _WF, overrides)
    application.state.orchestrator = object()
    return application


@pytest.fixture
def client(app):
    return behaviour_client(app)


def _workflow(**extra) -> dict:
    """A running two-step workflow, ``s1`` waiting for approval."""
    scan = {"step_id": "s1", "description": "scan", "agent_type": "security", "action": "port scan"}
    report = {"step_id": "s2", "description": "report", "agent_type": "orchestrator", "action": "summarise"}
    steps = [{**scan, "status": "waiting_approval"}, {**report, "status": "pending"}]
    base = {"user_message": "build", "classification": "deploy", "steps": steps, "current_step": 0, "status": "running"}
    return {**base, **extra}


_ENDPOINTS = [
    ("list_active_workflows", lambda c: c.get(f"{_WF}/workflows")),
    ("get_workflow_details", lambda c: c.get(f"{_WF}/workflow/wf-1")),
    ("get_workflow_status", lambda c: c.get(f"{_WF}/workflow/wf-1/status")),
    ("approve_workflow_step", lambda c: c.post(f"{_WF}/workflow/wf-1/approve", json=_APPROVAL)),
    ("execute_workflow", lambda c: c.post(f"{_WF}/execute", json={"user_message": "build it"})),
    ("cancel_workflow", lambda c: c.delete(f"{_WF}/workflow/wf-1")),
    ("get_pending_approvals", lambda c: c.get(f"{_WF}/workflow/wf-1/pending_approvals")),
]
_IDS = [e[0] for e in _ENDPOINTS]
_LOOKUPS = [e for e in _ENDPOINTS if e[0] not in ("list_active_workflows", "execute_workflow")]
_STORE_BACKED = [e for e in _ENDPOINTS if e[0] != "execute_workflow"]


def _deny() -> None:
    raise HTTPException(status_code=403, detail="Admin permission required for this operation")


@pytest.mark.parametrize(("operation", "call"), _ENDPOINTS, ids=_IDS)
def test_a_non_admin_gets_403_and_nothing_runs(client, app, store, operation, call) -> None:
    app.dependency_overrides[workflow_api.check_admin_permission] = _deny
    store.active["wf-1"] = _workflow()

    response = call(client)

    assert response.status_code == 403
    assert response.json() == {"detail": "Admin permission required for this operation"}
    assert store.active["wf-1"]["status"] == "running"
    store.complex.assert_not_awaited()
    store.publish.assert_not_awaited()


@pytest.mark.parametrize(("operation", "call"), _LOOKUPS, ids=[e[0] for e in _LOOKUPS])
def test_an_unknown_workflow_is_a_404(client, store, operation, call) -> None:
    response = call(client)

    assert (response.status_code, response.json()) == (404, _NOT_FOUND)
    store.publish.assert_not_awaited()


@pytest.mark.parametrize(("operation", "call"), _STORE_BACKED, ids=[e[0] for e in _STORE_BACKED])
def test_a_failing_store_is_a_fixed_500_envelope_that_never_leaks(client, monkeypatch, operation, call) -> None:
    monkeypatch.setattr(workflow_api, "active_workflows", _Boom())

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


# --------------------------------------------------------------------- GET /workflows


def test_listing_without_workflows_is_empty(client) -> None:
    response = client.get(f"{_WF}/workflows")

    assert response.status_code == 200
    assert response.json() == {"success": True, "active_workflows": 0, "workflows": []}


def test_listing_returns_a_summary_of_each_in_memory_workflow(client, store) -> None:
    store.active["wf-1"] = _workflow(current_step=1)

    response = client.get(f"{_WF}/workflows")

    body = response.json()
    assert (response.status_code, body["success"], body["active_workflows"]) == (200, True, 1)
    summary = body["workflows"][0]
    assert (summary["workflow_id"], summary["user_message"], summary["classification"]) == ("wf-1", "build", "deploy")
    assert (summary["total_steps"], summary["current_step"], summary["status"]) == (2, 1, "running")
    store.machine.list_active.assert_awaited_once()


def test_a_redis_persisted_workflow_is_listed_and_wins_over_the_in_memory_copy(client, store) -> None:
    # Its phase name is the status; before the fix the phase name went into the int ``current_step`` and every
    # Redis-persisted workflow made the listing a 500. The state is what the real state machine stores: planned
    # actions as dicts in steps_remaining, and the phase left (planning) appended to steps_completed.
    persisted = SimpleNamespace(
        workflow_id="wf-1",
        goal="deploy it",
        metadata={"classification": "deploy"},
        created_at="t0",
        steps_completed=["planning"],
        steps_remaining=[{"name": "execute"}, {"name": "verify"}],
        current_step="executing",
        done=False,
    )
    store.machine.list_active.return_value = [persisted]
    store.active["wf-1"] = _workflow()

    response = client.get(f"{_WF}/workflows")

    assert response.status_code == 200, response.text
    (summary,) = response.json()["workflows"]
    assert (summary["workflow_id"], summary["user_message"]) == ("wf-1", "deploy it")
    assert summary["classification"] == "deploy"
    assert (summary["total_steps"], summary["current_step"], summary["status"]) == (2, 0, "executing")
    persisted.done = True
    (done,) = client.get(f"{_WF}/workflows").json()["workflows"]
    assert (done["total_steps"], done["current_step"]) == (2, 2)


def test_listing_survives_an_unreachable_redis_with_the_in_memory_workflows(client, store) -> None:
    store.machine.list_active.side_effect = RuntimeError(LEAK)
    store.active["wf-1"] = _workflow()

    response = client.get(f"{_WF}/workflows")

    assert response.status_code == 200
    assert [w["workflow_id"] for w in response.json()["workflows"]] == ["wf-1"]
    assert LEAK not in response.text


# --------------------------------------------------------- GET /workflow/{id} and /status


def test_details_return_the_workflow(client, store) -> None:
    store.active["wf-1"] = _workflow()

    response = client.get(f"{_WF}/workflow/wf-1")

    assert response.status_code == 200
    assert response.json() == {"success": True, "workflow": store.active["wf-1"]}


def test_status_reports_the_progress_and_the_current_step(client, store) -> None:
    store.active["wf-1"] = _workflow(current_step=1, estimated_remaining="2m")

    response = client.get(f"{_WF}/workflow/wf-1/status")

    body = response.json()
    assert response.status_code == 200
    assert (body["workflow_id"], body["status"]) == ("wf-1", "running")
    assert (body["current_step"], body["total_steps"]) == (1, 2)
    assert (body["progress"], body["estimated_remaining"]) == (0.5, "2m")
    assert body["current_step_info"]["step_id"] == "s2"


@pytest.mark.parametrize(("steps", "current", "progress"), [([], 0, 0.0), ([{"step_id": "s1"}], 1, 1.0)])
def test_status_past_the_last_step_or_without_steps_has_no_current_step(
    client, store, steps, current, progress
) -> None:
    store.active["wf-1"] = _workflow(steps=steps, current_step=current)

    body = client.get(f"{_WF}/workflow/wf-1/status").json()

    assert (body["current_step_info"], body["progress"], body["estimated_remaining"]) == (None, progress, "unknown")


# ------------------------------------------------------ GET /workflow/{id}/pending_approvals


def test_pending_approvals_list_only_the_steps_waiting_for_approval(client, store) -> None:
    store.active["wf-1"] = _workflow()

    response = client.get(f"{_WF}/workflow/wf-1/pending_approvals")

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "workflow_id": "wf-1",
        "pending_approvals": [
            {"step_id": "s1", "description": "scan", "agent_type": "security", "action": "port scan", "context": {}}
        ],
    }


def test_pending_approvals_are_empty_when_no_step_waits(client, store) -> None:
    store.active["wf-1"] = _workflow(steps=[])

    body = client.get(f"{_WF}/workflow/wf-1/pending_approvals").json()

    assert body["pending_approvals"] == []


# --------------------------------------------------------------------- POST /workflow/{id}/approve


@pytest.mark.parametrize(
    ("approved", "message", "next_action", "status", "decision"),
    [
        (True, "Workflow step approved", "continue_execution", "approved", "approved"),
        (False, "Workflow step denied", "workflow_cancelled", "denied", "rejected"),
    ],
)
def test_a_decision_resolves_the_pending_step_and_publishes_it(
    client, store, approved, message, next_action, status, decision
) -> None:
    store.active["wf-1"] = _workflow()
    future = store.pending["wf-1_s1"] = _Pending()
    body = {**_APPROVAL, "approved": approved, "user_input": {"note": "ok"}}

    response = client.post(f"{_WF}/workflow/wf-1/approve", json=body)

    assert response.status_code == 200
    assert response.json() == {"success": True, "message": message, "next_action": next_action}
    assert future.result == {"approved": approved, "user_input": {"note": "ok"}, "timestamp": 1.0}
    assert store.pending == {}
    assert (store.active["wf-1"]["steps"][0]["status"], store.active["wf-1"]["steps"][0]["user_response"]) == (
        status,
        {"note": "ok"},
    )
    store.metrics.record_workflow_approval.assert_called_once_with(workflow_type="deploy", decision=decision)
    event = {"workflow_id": "wf-1", "step_id": "s1", "approved": approved, "user_input": {"note": "ok"}}
    store.publish.assert_awaited_once_with(
        "workflow:wf-1", "workflow_approval", event, persist=workflow_api.PersistStrategy.NONE
    )


def test_an_approval_nobody_is_waiting_for_is_a_404_and_publishes_nothing(client, store) -> None:
    store.active["wf-1"] = _workflow()

    response = client.post(f"{_WF}/workflow/wf-1/approve", json=_APPROVAL)

    assert (response.status_code, response.json()) == (404, {"detail": "No pending approval for this workflow step"})
    store.publish.assert_not_awaited()
    assert store.active["wf-1"]["steps"][0]["status"] == "waiting_approval"


# --------------------------------------------------------------------- DELETE /workflow/{id}


def test_cancelling_marks_the_workflow_cancels_its_approvals_and_publishes(client, store) -> None:
    store.active["wf-1"] = _workflow()
    mine, other = _Pending(), _Pending()
    store.pending.update({"wf-1_s1": mine, "wf-10_s1": other})  # "wf-10" shares the prefix "wf-1"

    response = client.delete(f"{_WF}/workflow/wf-1")

    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "Workflow cancelled successfully"}
    assert store.active["wf-1"]["status"] == "cancelled"
    assert store.active["wf-1"]["cancelled_at"]
    assert (mine.cancelled, other.cancelled, list(store.pending)) == (True, False, ["wf-10_s1"])
    store.publish.assert_awaited_once_with(
        "workflow:wf-1",
        "workflow_cancelled",
        {"workflow_id": "wf-1", "user_message": "build"},
        persist=workflow_api.PersistStrategy.NONE,
    )


# --------------------------------------------------------------------- POST /execute


class _Patterns:
    """Stands in for ``ConversationPatterns``: ``kind`` is what every message classifies as."""

    def __init__(self, kind) -> None:
        self.kind = kind

    def classify_message(self, _message):
        return self.kind

    def get_response_template(self, kind) -> str:
        return f"reply to {kind}"


@pytest.fixture
def complex_message(monkeypatch, store):
    """Every message classifies as complex; the delegate returns an accepted orchestration."""
    monkeypatch.setattr(workflow_api, "_conversation_patterns", _Patterns(None))
    store.complex.return_value = {
        "success": True,
        "type": "workflow_orchestration",
        "workflow_id": "wf-9",
        "execution_started": True,
        "status_endpoint": "/status/wf-9",
    }
    return store


def test_execute_without_an_orchestrator_is_a_422(client, app, store) -> None:
    app.state.orchestrator = None

    response = client.post(f"{_WF}/execute", json={"user_message": "hi"})

    assert response.status_code == 422
    assert response.json() == {"detail": "Main orchestrator not available - application not fully initialized"}
    store.complex.assert_not_awaited()


def test_a_trivial_message_gets_the_canned_reply_without_a_workflow(client, store, monkeypatch) -> None:
    monkeypatch.setattr(workflow_api, "_conversation_patterns", _Patterns("greeting"))

    response = client.post(f"{_WF}/execute", json={"user_message": "hello"})

    body = response.json()
    assert response.status_code == 200
    assert (body["success"], body["type"], body["result"]) == (True, "lightweight_response", "reply to greeting")
    assert (body["routing_method"], body["workflow_id"]) == ("conversation_pattern_match", None)
    store.complex.assert_not_awaited()


def test_a_complex_message_starts_a_workflow_owned_by_the_caller(client, complex_message) -> None:
    response = client.post(f"{_WF}/execute", json={"user_message": "build it"})

    body = response.json()
    assert response.status_code == 200
    assert (body["type"], body["workflow_id"], body["execution_started"]) == ("workflow_orchestration", "wf-9", True)
    assert body["status_endpoint"] == "/status/wf-9"
    call = complex_message.complex.await_args
    assert call.args[0].user_message == "build it"
    assert (len(call.args[2]), call.kwargs) == (36, {"owner_id": "owner-1"})  # a fresh uuid session id


def test_a_failing_complex_workflow_is_a_500_that_hides_the_cause(client, complex_message) -> None:
    complex_message.complex.side_effect = RuntimeError(LEAK)

    response = client.post(f"{_WF}/execute", json={"user_message": "build it"})

    assert (response.status_code, response.json()) == (500, {"detail": "Workflow execution failed"})
    assert LEAK not in response.text


def test_an_unexpected_failure_before_routing_is_a_fixed_500_envelope(client, monkeypatch) -> None:
    def _broken(_request):
        raise RuntimeError(LEAK)

    monkeypatch.setattr(workflow_api, "_validate_orchestrator", _broken)

    response = client.post(f"{_WF}/execute", json={"user_message": "build it"})

    assert _error(response, 500, "server_error", "execute_workflow") == {"operation": "execute_workflow"}
