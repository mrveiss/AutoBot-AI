# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow-secret writes are in the audit trail by name, actor and operation, never by value (#22627).

The real ``api.secrets_audit`` and ``services.audit.outcome`` run; only the audit store's own writes and the
secrets store are stood in for.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import workflow_secrets as routes
from api.schemas_workflows import WorkflowSecretCreateRequest, WorkflowSecretUpdateRequest

_NAME = "BILLING_GATEWAY_LOGIN"
_VALUE = "value-that-must-not-be-recorded"  # nosec B105  # test fixture
_USER = {"sub": "s-1", "username": "alice"}


@pytest.fixture
def trail():
    """What was written: ``rows`` are the durable attempt and outcome events, ``plain`` the best-effort ones."""
    state = SimpleNamespace(rows=[], stored=True, svc=MagicMock(), order=[])

    async def record(event) -> bool:
        state.rows.append(event)
        state.order.append(event.outcome)
        return state.stored

    with (
        patch("services.audit.audit.record_committed", record),
        patch("api.secrets_audit.audit_log", AsyncMock(return_value=True)) as plain,
        patch("api.secrets_audit.get_client_ip", return_value="203.0.113.9"),
        patch.object(routes, "_svc", return_value=state.svc),
    ):
        state.plain = plain
        yield state


def _request() -> MagicMock:
    return MagicMock(state=SimpleNamespace())


def _update():
    return routes.update_workflow_secret(_NAME, WorkflowSecretUpdateRequest(value=_VALUE), _request(), _USER)


def _delete():
    return routes.delete_workflow_secret(_NAME, _request(), _USER)


def _create():
    return routes.create_workflow_secret(WorkflowSecretCreateRequest(name=_NAME, value=_VALUE), _request(), _USER)


_CHANGES = [(_update, "update_secret", "secret.update"), (_delete, "delete_secret", "secret.delete")]


@pytest.mark.asyncio
async def test_a_create_is_recorded_once_without_the_value(trail):
    trail.svc.create_secret.return_value = {"id": "row-1", "name": _NAME}
    await _create()
    trail.plain.assert_awaited_once()
    args, kwargs = trail.plain.await_args
    assert args == ("secret.create", "success") and kwargs["user_id"] == "s-1"
    assert kwargs["details"] == {"name": _NAME, "phase": "completed"}
    assert _VALUE not in repr(trail.plain.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status_code"), [(ValueError, 409), (RuntimeError, 500)])
async def test_a_refused_create_is_recorded_by_the_kind_of_failure_only(trail, error, status_code):
    trail.svc.create_secret.side_effect = error(f"cannot store {_VALUE}")
    with pytest.raises(HTTPException) as refused:
        await _create()
    assert refused.value.status_code == status_code
    trail.plain.assert_awaited_once()
    assert trail.plain.await_args.args == ("secret.create", "failed")
    assert trail.plain.await_args.kwargs["details"]["reason"] == error.__name__
    assert _VALUE not in repr(trail.plain.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize(("call", "method", "action"), _CHANGES)
async def test_a_change_is_recorded_before_it_runs_and_its_outcome_is_linked(trail, call, method, action):
    getattr(trail.svc, method).side_effect = lambda **_kw: trail.order.append("changed") or True
    await call()
    assert trail.order == ["attempted", "changed", "success"]
    attempt, outcome = trail.rows
    assert [(row.action, row.actor_id) for row in trail.rows] == [(action, "s-1")] * 2
    assert outcome.metadata["attempt_id"] == attempt.id
    assert all(row.metadata["details"]["name"] == _NAME and _VALUE not in repr(row) for row in trail.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(("call", "method", "action"), _CHANGES)
async def test_a_change_that_cannot_be_recorded_first_does_not_happen(trail, call, method, action):
    trail.stored = False
    with pytest.raises(HTTPException) as refused:
        await call()
    assert refused.value.status_code == 503
    getattr(trail.svc, method).assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("call", "method", "action"), _CHANGES)
@pytest.mark.parametrize(
    ("answer", "outcome", "status_code"),
    [([False], "denied", 404), (RuntimeError(f"cannot store {_VALUE}"), "failed", 500)],
)
async def test_a_change_that_did_not_happen_is_not_recorded_as_done(
    trail, call, method, action, answer, outcome, status_code
):
    getattr(trail.svc, method).side_effect = answer
    with pytest.raises(HTTPException) as refused:
        await call()
    assert refused.value.status_code == status_code
    assert trail.order == ["attempted", outcome]
    assert all(_VALUE not in repr(row) for row in trail.rows)
