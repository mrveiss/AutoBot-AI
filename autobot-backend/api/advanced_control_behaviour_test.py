# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.advanced_control`` streaming, takeover and information routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch94AdvancedControlStreamingAndTakeoverCRUD`` and
``TestBatch95AdvancedControlTakeoverManagement`` (and the endpoint-level half of ``TestBatch96``): a failing
collaborator is a fixed 500 envelope (``ADVANCED_CONTROL`` prefix, category ``server_error``) that never carries its
cause, a refusal keeps its status (400 for an unknown trigger, 404 for an unknown session, 409 for a takeover that
cannot start), the admin gate refuses before any collaborator runs, and a success answers with the shape its response
model promises. The doubles are in ``tests/_advanced_control_behaviour_doubles.py``.

The system routes and the two WebSockets are in ``advanced_control_system_behaviour_test.py``. Not asserted here:
the 404/409 ``detail`` text of the takeover approve and execute refusals. Those routes still echo the manager's own
message, which #22959 replaces with fixed route-owned text, so only the statuses are asserted.
"""

from __future__ import annotations

from functools import partial
from unittest.mock import AsyncMock, Mock, NonCallableMock

import pytest

from api.advanced_control import TakeoverTrigger, TaskPriority
from constants.error_constants import ERR_SESSION_NOT_FOUND
from tests._advanced_control_behaviour_doubles import BASE, STREAM, control_client, install_advanced_control_doubles
from tests._behaviour_app import LEAK, assert_error_envelope

_error = partial(assert_error_envelope, prefix="ADVANCED_CONTROL")  # on every handler covered
_SID = "sess-1"
_TAKEOVER = {"trigger": "critical_error", "reason": "stuck"}


@pytest.fixture
def ns(monkeypatch):
    return install_advanced_control_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return control_client()


def _call(method: str, path: str, **kwargs):
    return lambda c: getattr(c, method)(f"{BASE}{path}", **kwargs)


def _fail(target: str, attribute: str, *, sync: bool = False):
    """A breaker that makes ``ns.<target>.<attribute>`` raise the marker text (``vnc`` is the VNC manager)."""

    def breaker(ns) -> None:
        owner = ns.desktop.vnc_manager if target == "vnc" else getattr(ns, target)
        setattr(owner, attribute, (Mock if sync else AsyncMock)(side_effect=KeyError(LEAK)))

    return breaker


_S = f"/takeover/sessions/{_SID}"
_ACTION = {"action_type": "click", "action_data": {}}
# (operation, verb, path, request body, collaborator, attribute that fails, that attribute is synchronous)
_ROWS = [
    ("create_streaming_session", "post", "/streaming/create", {"user_id": "u"}, "desktop", "create_streaming_session"),
    ("terminate_streaming_session", "delete", "/streaming/stream-1", None, "desktop", "terminate_streaming_session"),
    ("list_streaming_sessions", "get", "/streaming/sessions", None, "vnc", "list_active_sessions", True),
    ("get_streaming_capabilities", "get", "/streaming/capabilities", None, "desktop", "get_system_capabilities", True),
    ("request_takeover", "post", "/takeover/request", _TAKEOVER, "takeover", "request_takeover"),
    ("approve_takeover", "post", "/takeover/req-1/approve", {"human_operator": "h"}, "takeover", "approve_takeover"),
    ("execute_takeover_action", "post", f"{_S}/action", _ACTION, "takeover", "execute_takeover_action"),
    ("pause_takeover_session", "post", f"{_S}/pause", None, "takeover", "pause_takeover_session"),
    ("resume_takeover_session", "post", f"{_S}/resume", None, "takeover", "resume_takeover_session"),
    ("complete_takeover_session", "post", f"{_S}/complete", {}, "takeover", "complete_takeover_session"),
    ("get_pending_takeovers", "get", "/takeover/pending", None, "takeover", "get_pending_requests"),
    ("get_active_takeovers", "get", "/takeover/active", None, "takeover", "get_active_sessions"),
    ("get_takeover_status", "get", "/takeover/status", None, "takeover", "get_system_status"),
]
_ENDPOINTS = [
    (op, _call(verb, path, **({} if body is None else {"json": body})), _fail(target, attr, sync=bool(rest)))
    for op, verb, path, body, target, attr, *rest in _ROWS
]


@pytest.mark.parametrize(("operation", "call", "breaker"), _ENDPOINTS, ids=[e[0] for e in _ENDPOINTS])
def test_a_failing_collaborator_is_a_fixed_500_envelope_that_never_leaks(client, ns, operation, call, breaker):
    breaker(ns)

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


@pytest.mark.parametrize(("operation", "call", "breaker"), _ENDPOINTS, ids=[e[0] for e in _ENDPOINTS])
def test_a_non_admin_is_refused_before_any_collaborator_runs(ns, operation, call, breaker):
    response = call(control_client(admin=False))

    assert (response.status_code, response.json()["detail"]) == (403, "Admin access required")
    doubles = [*vars(ns.desktop).values(), *vars(ns.desktop.vnc_manager).values(), *vars(ns.takeover).values()]
    assert [d for d in doubles if isinstance(d, NonCallableMock) and d.called] == []


def test_creating_a_streaming_session_answers_with_the_manager_session_and_records_it(client, ns) -> None:
    response = client.post(f"{BASE}/streaming/create", json={"user_id": "u", "resolution": "800x600", "depth": 16})

    assert (response.status_code, response.json()) == (200, STREAM)
    ns.desktop.create_streaming_session.assert_awaited_once_with(
        user_id="u", session_config={"resolution": "800x600", "depth": 16}
    )
    ns.tracker.outputs.assert_called_once_with({"session_id": "stream-1"})


def test_terminating_a_streaming_session_confirms_it_and_an_unknown_one_is_a_404(client, ns) -> None:
    ok = client.delete(f"{BASE}/streaming/stream-1")
    ns.desktop.terminate_streaming_session.return_value = False
    missing = client.delete(f"{BASE}/streaming/gone")

    assert (ok.status_code, ok.json()) == (200, {"success": True, "session_id": "stream-1"})
    assert (missing.status_code, missing.json()["detail"]) == (404, ERR_SESSION_NOT_FOUND)


def test_listing_streaming_sessions_and_capabilities_answer_with_the_manager_data(client) -> None:
    sessions = client.get(f"{BASE}/streaming/sessions")
    capabilities = client.get(f"{BASE}/streaming/capabilities")

    assert (sessions.status_code, sessions.json()) == (200, {"sessions": [{"session_id": "stream-1"}], "count": 1})
    assert (capabilities.status_code, capabilities.json()) == (
        200,
        {"vnc": True, "max_sessions": 4, "novnc_available": True},
    )


def test_requesting_a_takeover_maps_the_trigger_and_priority_names_to_enums(client, ns) -> None:
    body = {**_TAKEOVER, "priority": "low", "requesting_agent": "a", "affected_tasks": ["t"], "auto_approve": True}

    response = client.post(f"{BASE}/takeover/request", json={**body, "timeout_minutes": 5})

    assert (response.status_code, response.json()) == (200, {"success": True, "request_id": "req-1"})
    ns.takeover.request_takeover.assert_awaited_once_with(
        trigger=TakeoverTrigger.CRITICAL_ERROR,
        reason="stuck",
        requesting_agent="a",
        affected_tasks=["t"],
        priority=TaskPriority.LOW,
        timeout_minutes=5,
        auto_approve=True,
    )


def test_an_unknown_priority_defaults_to_high_and_an_unknown_trigger_is_a_400(client, ns) -> None:
    defaulted = client.post(f"{BASE}/takeover/request", json={**_TAKEOVER, "priority": "nonsense"})
    refused = client.post(f"{BASE}/takeover/request", json={"trigger": "nonsense", "reason": "r"})

    assert defaulted.status_code == 200
    assert ns.takeover.request_takeover.await_args.kwargs["priority"] == TaskPriority.HIGH
    assert (refused.status_code, refused.json()["detail"]) == (400, "Invalid trigger: nonsense")
    assert ns.takeover.request_takeover.await_count == 1


def test_approving_a_takeover_answers_with_the_session_and_maps_manager_refusals(client, ns) -> None:
    body = {"human_operator": "h", "takeover_scope": {"x": 1}}
    approved = client.post(f"{BASE}/takeover/req-1/approve", json=body)
    ns.takeover.approve_takeover.side_effect = ValueError("no such request")
    unknown = client.post(f"{BASE}/takeover/req-1/approve", json=body)
    ns.takeover.approve_takeover.side_effect = RuntimeError("already approved")
    conflict = client.post(f"{BASE}/takeover/req-1/approve", json=body)

    assert (approved.status_code, approved.json()) == (200, {"success": True, "session_id": _SID})
    assert (unknown.status_code, conflict.status_code) == (404, 409)


def test_a_takeover_action_answers_with_the_result_and_an_unknown_session_is_a_404(client, ns) -> None:
    body = {"action_type": "click", "action_data": {"x": 1}}
    done = client.post(f"{BASE}/takeover/sessions/{_SID}/action", json=body)
    ns.takeover.execute_takeover_action.side_effect = ValueError("unknown session")
    refused = client.post(f"{BASE}/takeover/sessions/{_SID}/action", json=body)

    assert (done.status_code, done.json()) == (200, {"success": True, "result": {"clicked": True}})
    assert refused.status_code == 404


@pytest.mark.parametrize(
    ("verb", "state", "refusal"),
    [
        ("pause", "paused", "Session not found or not pausable"),
        ("resume", "active", "Session not found or not resumable"),
        ("complete", "completed", ERR_SESSION_NOT_FOUND),
    ],
)
def test_a_session_transition_reports_its_new_state_and_a_refused_one_is_a_404(
    client, ns, verb, state, refusal
) -> None:
    ok = client.post(f"{BASE}/takeover/sessions/{_SID}/{verb}", json={})
    getattr(ns.takeover, f"{verb}_takeover_session").return_value = False
    refused = client.post(f"{BASE}/takeover/sessions/{_SID}/{verb}", json={})

    assert (ok.status_code, ok.json()) == (200, {"success": True, "session_id": _SID, "status": state})
    assert (refused.status_code, refused.json()["detail"]) == (404, refusal)


def test_completing_a_session_forwards_the_resolution_with_a_default(client, ns) -> None:
    client.post(f"{BASE}/takeover/sessions/{_SID}/complete", json={"resolution": "fixed", "handback_notes": "n"})
    client.post(f"{BASE}/takeover/sessions/{_SID}/complete", json={})

    first, second = ns.takeover.complete_takeover_session.await_args_list
    assert first.kwargs == {"session_id": _SID, "resolution": "fixed", "handback_notes": "n"}
    assert second.kwargs == {"session_id": _SID, "resolution": "Session completed", "handback_notes": None}


def test_the_takeover_listings_answer_with_their_items_and_a_count(client) -> None:
    pending = client.get(f"{BASE}/takeover/pending")
    active = client.get(f"{BASE}/takeover/active")
    status = client.get(f"{BASE}/takeover/status")

    assert pending.json() == {"pending_requests": [{"request_id": "req-1"}], "count": 1}
    assert active.json() == {"active_sessions": [{"session_id": "sess-1"}, {"session_id": "sess-2"}], "count": 2}
    assert (status.status_code, status.json()) == (200, {"active": 2, "pending": 1})


def test_the_information_route_lists_its_endpoints_and_declares_no_invented_version(client) -> None:
    response = client.get(f"{BASE}/")

    body = response.json()
    assert (response.status_code, body["name"], body["version"]) == (200, "Advanced Control Interface", "unknown")
    assert set(body["endpoints"]) == {"streaming", "takeover", "system", "websockets"}
    assert body["features"]
