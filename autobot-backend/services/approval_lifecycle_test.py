# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The transition rules both approval callers share (#17043)."""

import uuid
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalStatus
from services.approval_lifecycle import (
    ApprovalTransitionRefused,
    approval_context_stamp_statement,
    decide_locked_approval,
    pending_approval_clauses,
)

_PENDING = (ApprovalStatus.PENDING.value,)


def _session() -> AsyncMock:
    session = AsyncMock()
    session.add = MagicMock()  # synchronous on a real session
    return session


def _row(status: ApprovalStatus = ApprovalStatus.PENDING, expires_at=None) -> MagicMock:
    row = MagicMock(spec=Approval)
    row.status, row.expires_at, row.decided_by_user, row.decided_at = status.value, expires_at, None, None
    return row


async def _refused(row: MagicMock, new_status: ApprovalStatus, allowed_from=_PENDING) -> None:
    session = _session()
    before = row.status
    with pytest.raises(ApprovalTransitionRefused):
        await decide_locked_approval(session, row, new_status, "alice", allowed_from=allowed_from)
    assert (row.status, row.decided_by_user, row.decided_at) == (before, None, None)
    session.flush.assert_not_awaited()
    session.add.assert_not_called()


@pytest.mark.asyncio
async def test_a_pending_row_records_who_decided_it() -> None:
    row, session = _row(), _session()

    await decide_locked_approval(session, row, ApprovalStatus.APPROVED, "alice", allowed_from=_PENDING)

    assert (row.status, row.decided_by_user) == (ApprovalStatus.APPROVED.value, "alice")
    assert row.decided_at is not None
    session.flush.assert_awaited_once()
    assert session.add.call_args[0][0].body == "Status pending -> approved by alice."


@pytest.mark.asyncio
async def test_an_expired_row_is_not_decided() -> None:
    await _refused(_row(expires_at=now_utc() - timedelta(minutes=1)), ApprovalStatus.APPROVED)


@pytest.mark.asyncio
async def test_a_caller_can_narrow_the_transitions_but_not_widen_them() -> None:
    await _refused(_row(ApprovalStatus.REVISION_REQUESTED), ApprovalStatus.APPROVED)
    await _refused(_row(ApprovalStatus.REJECTED), ApprovalStatus.APPROVED, (ApprovalStatus.REJECTED.value,))


def test_pending_rows_of_a_scope_exclude_other_scopes_and_expired_ones() -> None:
    unscoped = " AND ".join(str(clause) for clause in pending_approval_clauses(None))
    scoped = " AND ".join(str(clause) for clause in pending_approval_clauses(uuid.uuid4()))

    assert "approvals.company_id IS NULL" in unscoped
    assert "approvals.company_id = " in scoped
    assert "approvals.status = " in unscoped and "approvals.status = " in scoped
    assert "approvals.expires_at > " in scoped


def test_a_context_stamp_matches_no_row_that_already_has_the_key() -> None:
    compiled = approval_context_stamp_statement(uuid.uuid4(), "outcome", "done").compile(dialect=postgresql.dialect())

    assert " IS NULL" in str(compiled).split(" WHERE ", 1)[1]
    assert "outcome" in list(compiled.params.values())
