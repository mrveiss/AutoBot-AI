# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The coordinator's admin-maintenance path (#17850, #17773): admin only, attributable, audited before it runs."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.secrets_vault import VaultRef
from services.envelope_secrets_service import SecretAccessError
from services.secrets_coordinator import SecretsCoordinator
from services.secrets_maintenance import MaintenanceActor, MaintenanceAuditError
from tests.helpers._audit_double import audit_log_shim

_ADMIN = uuid.UUID(int=7)
_SECRET = uuid.UUID(int=1)
_ACTOR = MaintenanceActor(_ADMIN, "approval-42")
_OWNER = VaultRef.parse("user:" + str(uuid.UUID(int=5)))


def _coordinator(monkeypatch, *, audit_written=True, check_admin=False):
    """A coordinator whose ADMIN CHECK is stubbed unless ``check_admin``: this file pins ordering and audit; the check itself is exercised
    against a real database in ``tests/migrations/test_secrets_maintenance_admin_17850.py``."""
    service = MagicMock(read=AsyncMock(return_value=b"value"), delete=AsyncMock())
    coordinator = SecretsCoordinator(service)
    monkeypatch.setattr(coordinator, "_owner_vault", AsyncMock(return_value=_OWNER))
    if not check_admin:
        monkeypatch.setattr(coordinator, "_load_maintenance_actor", AsyncMock())
    audit = AsyncMock(return_value=audit_written)
    monkeypatch.setattr("services.audit.audit.record_committed", audit_log_shim(audit))
    return coordinator, service, audit


@pytest.mark.asyncio
async def test_a_maintenance_read_writes_its_audit_row_first_and_opens_through_the_owner_vault(monkeypatch):
    coordinator, service, audit = _coordinator(monkeypatch)
    value = await coordinator.maintenance_read(MagicMock(), actor=_ACTOR, secret_id=_SECRET)
    assert value == b"value"
    assert [c.kwargs["result"] for c in audit.await_args_list] == ["attempted", "success"]
    kwargs = audit.await_args_list[0].kwargs
    assert kwargs["user_id"] == str(_ADMIN) and kwargs["resource"] == f"secret:{_SECRET}" and kwargs["durable"] is True
    assert kwargs["details"] == {"operation": "maintenance_read", "reference": "approval-42"}
    assert service.read.await_args.kwargs["accessible_vaults"] == [_OWNER]


@pytest.mark.asyncio
async def test_a_maintenance_delete_is_audited_before_the_delete_runs(monkeypatch):
    coordinator, service, audit = _coordinator(monkeypatch)
    order: list[str] = []
    audit.side_effect = lambda *a, **k: order.append("audit") or True
    service.delete.side_effect = lambda *a, **k: order.append("delete")
    session = MagicMock(commit=AsyncMock(side_effect=lambda: order.append("commit")))
    await coordinator.maintenance_delete(session, actor=_ACTOR, secret_id=_SECRET)
    assert order == ["audit", "delete", "commit", "audit"]  # the attempt, the delete, its commit, then its outcome
    assert audit.await_args.kwargs["details"]["operation"] == "maintenance_delete"
    assert audit.await_args.kwargs["result"] == "success"


@pytest.mark.asyncio
async def test_a_failed_commit_is_a_failed_outcome_never_a_success_row(monkeypatch):
    coordinator, _, audit = _coordinator(monkeypatch)
    session = MagicMock(commit=AsyncMock(side_effect=RuntimeError("commit lost")))
    with pytest.raises(RuntimeError):
        await coordinator.maintenance_delete(session, actor=_ACTOR, secret_id=_SECRET)
    assert [c.kwargs["result"] for c in audit.await_args_list] == ["attempted", "failed"]


@pytest.mark.asyncio
async def test_no_read_or_delete_runs_when_the_audit_row_cannot_be_written(monkeypatch):
    coordinator, service, _ = _coordinator(monkeypatch, audit_written=False)
    with pytest.raises(MaintenanceAuditError):
        await coordinator.maintenance_read(MagicMock(), actor=_ACTOR, secret_id=_SECRET)
    with pytest.raises(MaintenanceAuditError):
        await coordinator.maintenance_delete(MagicMock(), actor=_ACTOR, secret_id=_SECRET)
    service.read.assert_not_called()
    service.delete.assert_not_called()


@pytest.mark.asyncio
async def test_the_audit_row_carries_ids_and_a_reference_never_a_value_or_name(monkeypatch):
    coordinator, _, audit = _coordinator(monkeypatch)
    await coordinator.maintenance_read(MagicMock(), actor=_ACTOR, secret_id=_SECRET)
    assert "value" not in repr(audit.await_args)


def _session_holding(**user_fields):
    """A session whose ``get`` returns a user row with *user_fields* (None for no row)."""
    user = SimpleNamespace(deleted_at=None, **user_fields)
    return MagicMock(get=AsyncMock(return_value=user))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields",
    [{"is_platform_admin": False}, {"is_platform_admin": True, "is_active": False}],
    ids=["non-admin", "inactive-admin"],
)
async def test_the_stored_user_decides_and_a_refused_actor_runs_nothing(monkeypatch, fields):
    coordinator, service, audit = _coordinator(monkeypatch, check_admin=True)
    session = _session_holding(**{"is_active": True, **fields})
    with pytest.raises(SecretAccessError):
        await coordinator.maintenance_read(session, actor=_ACTOR, secret_id=_SECRET)
    with pytest.raises(SecretAccessError):
        await coordinator.maintenance_delete(session, actor=_ACTOR, secret_id=_SECRET)
    service.read.assert_not_called()
    service.delete.assert_not_called()
    audit.assert_not_called()


@pytest.mark.asyncio
async def test_a_stored_platform_admin_passes_the_canonical_role_check(monkeypatch):
    coordinator, service, audit = _coordinator(monkeypatch, check_admin=True)
    await coordinator.maintenance_read(
        _session_holding(is_active=True, is_platform_admin=True), actor=_ACTOR, secret_id=_SECRET
    )
    assert audit.await_count == 2  # the attempt and its outcome
    service.read.assert_awaited_once()
