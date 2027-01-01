# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Accepting audit chain findings against a real PostgreSQL, with the database guard (#23983).

A chain with a fault on record is never guarded (#22004). Once the fault is accepted, the next full
verification counts as a success and switches the guard on; the guard takes a later acceptance too and keeps it.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

import tests.migrations.test_audit_chain as chain
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession
from tests.migrations.conftest import requires_postgres

pytestmark = [pytest.mark.migration_gate, requires_postgres]

chain_env = chain.chain_env
migrated = chain.migrated
published = chain.published

_PROPOSER, _APPROVER = uuid.UUID(int=1), uuid.UUID(int=2)
_GUARDS = "SELECT count(*) FROM audit_chain_anchors WHERE kind = 'guard'"
_ACCEPTANCES = "SELECT count(*) FROM audit_chain_anchors WHERE kind = 'acceptance'"


@pytest.fixture
def accept(published, approval_chain, monkeypatch):  # noqa: F811
    """``accept()``: propose through the route as one admin, approve as another."""
    import api.audit as route
    from services import approval_four_eyes, audit_acceptance_action
    from services.approval_gate_service import ApprovalGateService
    from services.audit import audit

    sessions, _ = published
    monkeypatch.setattr(audit_acceptance_action, "db_session_context", sessions.begin)
    monkeypatch.setattr(approval_four_eyes, "_platform_admin_ids", AsyncMock(return_value={_PROPOSER, _APPROVER}))
    monkeypatch.setattr(audit, "record_committed", AsyncMock(return_value=True))
    approval_chain.capture_audit("services.kb_cleanup_proposals.audit_log")
    audit_acceptance_action.register_audit_findings_accept()
    admin = {"user_id": str(_PROPOSER), "username": "ada", "auth_method": "jwt", "login_token": True}

    async def _accept() -> None:
        session = ApprovalClaimSession()
        await route.propose_audit_acceptance(
            request=MagicMock(),
            body=route.AuditAcceptanceRequest(reason="restored from our own backup"),
            current_user=admin,
            session=session,
            _human=None,
            admin_check=True,
        )
        await ApprovalGateService(session).approve(
            session.approval.id, decided_by="bob", comment=None, author_type="human", decider_id=_APPROVER
        )

    return _accept


async def test_accepting_the_fault_lets_the_next_full_verification_switch_the_guard_on(published, accept) -> None:
    from services.audit import chain_watch

    sessions, _ = published
    await chain._insert(sessions, 4)
    await chain_watch.verify_scheduled(full=True)  # publishes the head
    await chain._exec(sessions, "UPDATE audit_logs SET actor = 'changed' WHERE chain_seq = 2")
    assert not (await chain_watch.verify_scheduled(full=True)).ok
    assert await chain._scalar(sessions, _GUARDS) == 0
    await accept()
    before = await chain._rows_with_versions(sessions)
    report = await chain_watch.verify_scheduled(full=True)
    assert report.ok and report.accepted_counts == {"modified_row": 1}
    assert await chain._scalar(sessions, _GUARDS) == 1
    assert await chain._rows_with_versions(sessions) == before


async def test_with_the_guard_on_an_acceptance_is_still_added_and_then_kept(published, accept) -> None:
    from services.audit import chain_watch

    sessions, _ = published
    await chain._insert(sessions, 3)
    await chain_watch.verify_scheduled(full=True)
    await chain_watch.verify_scheduled(full=True)
    assert await chain._scalar(sessions, _GUARDS) == 1
    # The owner of the table lifts the guard to cut a row, as a mistaken maintenance step would.
    head = await chain._scalar(sessions, "SELECT max(chain_seq) FROM audit_logs")
    await chain._exec(sessions, "ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_guard_rows")
    await chain._exec(sessions, "DELETE FROM audit_logs WHERE chain_seq = :seq", seq=head)
    await chain._exec(sessions, "ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_guard_rows")
    await accept()
    assert await chain._scalar(sessions, _ACCEPTANCES) == 1
    assert (await chain_watch.verify_scheduled(full=True)).ok
    for statement in ("UPDATE audit_chain_anchors SET mac = mac", "DELETE FROM audit_chain_anchors"):
        with pytest.raises(DBAPIError, match="is refused"):
            await chain._exec(sessions, f"{statement} WHERE kind = 'acceptance'")


async def test_one_pending_proposal_is_enforced_by_the_database(migrated) -> None:
    from migrations.baseline import INDEX_MARKERS
    from models.approval import PENDING_AUDIT_ACCEPT_INDEX
    from services.audit_acceptance_action import ACTION

    sessions, _ = migrated
    assert INDEX_MARKERS["20270101_147"] == (("approvals", PENDING_AUDIT_ACCEPT_INDEX),)

    async def _propose(status: str) -> None:
        await chain._exec(
            sessions,
            "INSERT INTO approvals (id, title, approval_type, status, context, created_at) VALUES "
            "(gen_random_uuid(), 'accept', 'destructive_action', :status, "
            "jsonb_build_object('action', CAST(:action AS TEXT), 'scope', 'audit_chain'), now())",
            status=status,
            action=ACTION,
        )

    await _propose("rejected")
    await _propose("pending")
    await _propose("rejected")  # a decided one does not count
    with pytest.raises(IntegrityError, match=PENDING_AUDIT_ACCEPT_INDEX):
        await _propose("pending")
