# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow events are recorded in, and read from, the canonical audit trail (#18284)."""

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.schemas_workflows import WorkflowAuditLogEntry
from models.workflow_audit import WorkflowAuditLog
from services import workflow_permission_service as module
from services.audit.audit import AuditStoreUnavailable
from services.audit.taxonomy import AuditAction, AuditCategory, AuditFilter

_WORKFLOW = "wf-1"


def _at(hour: int) -> datetime:
    return datetime(2026, 1, 1, hour, tzinfo=timezone.utc)


def _event(hour: int, action: str) -> dict:
    return {
        "id": f"new-{hour}",
        "action": action,
        "actor_id": "user-a",
        "resource_id": _WORKFLOW,
        "metadata": {},
        "occurred_at": _at(hour).timestamp(),
    }


def _old_row(hour: int, action: str) -> WorkflowAuditLog:
    return WorkflowAuditLog(
        id=uuid.uuid4(),
        timestamp=_at(hour),
        user_id="user-b",
        workflow_id=_WORKFLOW,
        action=action,
        details={"k": "v"},
    )


def _session(rows: list) -> AsyncMock:
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    session = AsyncMock()
    session.execute.return_value = result
    return session


@pytest.mark.asyncio
async def test_an_action_is_recorded_on_the_canonical_trail_only(monkeypatch):
    record = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "record_committed", record)
    session = _session([])

    await module.WorkflowPermissionService(session).log_action(
        "user-a", _WORKFLOW, AuditAction.WORKFLOW_GRANT, {"role": "viewer"}
    )

    event = record.await_args.args[0]
    assert (event.category, event.action, event.actor_id) == (AuditCategory.SECURITY, "workflow.grant", "user-a")
    assert (event.resource_type, event.resource_id, event.metadata) == ("workflow", _WORKFLOW, {"role": "viewer"})
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_rows_from_before_the_switch_stay_in_the_answer(monkeypatch):
    query = AsyncMock(return_value=[_event(4, "workflow.revoke"), _event(2, "workflow.grant")])
    monkeypatch.setattr(module, "query_filtered", query)
    service = module.WorkflowPermissionService(_session([_old_row(3, "view"), _old_row(1, "grant")]))

    entries = await service.get_audit_log(_WORKFLOW, limit=2, offset=1)

    assert [WorkflowAuditLogEntry(**e).action for e in entries] == ["view", "grant"]
    assert [e["timestamp"] for e in entries] == [_at(3).isoformat(), _at(2).isoformat()]
    assert query.await_args.args[0] == AuditFilter(
        category=AuditCategory.SECURITY, resource_type="workflow", resource_id=_WORKFLOW
    )
    assert query.await_args.kwargs == {"limit": 3}


@pytest.mark.asyncio
async def test_an_unreadable_trail_is_an_error_not_a_short_history(monkeypatch):
    monkeypatch.setattr(module, "query_filtered", AsyncMock(side_effect=AuditStoreUnavailable("down")))
    service = module.WorkflowPermissionService(_session([_old_row(1, "grant")]))

    with pytest.raises(AuditStoreUnavailable):
        await service.get_audit_log(_WORKFLOW)
