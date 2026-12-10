# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The proposal carries SLM user ids; the SLM is called only after approval, and a failure is recorded (#18395)."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.user_management.legacy_email_scan import EmailScan
from models.approval import ApprovalStatus
from services.approval_execution import set_verified_decider
from user_management import legacy_email_audit as audit
from user_management import legacy_email_rewrite_action as action


def _slm_scan(rewritable: list[uuid.UUID], collided: list[uuid.UUID]) -> EmailScan:
    return EmailScan(fixable={i: "" for i in rewritable + collided}, collisions=set(collided))


def _session() -> MagicMock:
    session = MagicMock()
    result = MagicMock()
    result.all.return_value = []
    session.execute = AsyncMock(return_value=result)
    session.commit, session.rollback, session.add = AsyncMock(), AsyncMock(), MagicMock()
    return session


def _approval(slm_ids: list[uuid.UUID], user_ids: list[uuid.UUID] | None = None) -> MagicMock:
    approval = MagicMock()
    approval.id, approval.decided_by_user = uuid.uuid4(), "an-admin"
    approval.status = ApprovalStatus.APPROVED.value
    approval.context = {
        "action": action.ACTION,
        "user_ids": [str(i) for i in user_ids or []],
        "slm_ids": [str(i) for i in slm_ids],
        "digest": "d",
    }
    set_verified_decider(approval, uuid.uuid4())
    return approval


@pytest.mark.asyncio
async def test_proposal_includes_slm_ids_collisions_and_no_email() -> None:
    fix, other, c1, c2 = sorted(uuid.uuid4() for _ in range(4))
    create = AsyncMock()
    with (
        patch.object(audit, "pending_approval", AsyncMock(return_value=None)),
        patch.object(audit, "fetch_slm_scan", AsyncMock(return_value=_slm_scan([fix, other], [c1, c2]))),
        patch("services.approval_gate_service.ApprovalGateService.create_approval", create),
    ):
        counts = await audit.propose_legacy_email_rewrite(_session())
    context = create.await_args.kwargs["context"]
    assert context["slm_ids"] == [str(i) for i in sorted([fix, other])] and context["user_ids"] == []
    assert context["slm_collision_ids"] == [str(i) for i in sorted([c1, c2])]
    assert counts["proposed"] == 1 and counts["slm_rewritable"] == 2
    assert "@" not in repr(context) + create.await_args.kwargs["description"]


@pytest.mark.asyncio
async def test_an_unreadable_slm_leaves_the_backend_proposal_alone() -> None:
    with (
        patch.object(audit, "pending_approval", AsyncMock(return_value=None)),
        patch.object(audit, "fetch_slm_scan", AsyncMock(return_value=None)),
        patch("services.approval_gate_service.ApprovalGateService.create_approval", AsyncMock()) as create,
    ):
        counts = await audit.propose_legacy_email_rewrite(_session())
    create.assert_not_awaited()
    assert counts["proposed"] == 0


@pytest.mark.asyncio
async def test_the_slm_is_called_only_by_the_approved_executor_with_the_listed_ids() -> None:
    ids = [uuid.uuid4(), uuid.uuid4()]
    approval = _approval(ids)
    call, outcome = AsyncMock(return_value={"rewritten": 2, "skipped": 0}), AsyncMock(return_value=True)
    with (
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=MagicMock())),
        patch.object(action, "request_slm_rewrite", call),
    ):
        await action.execute_legacy_email_rewrite(approval, _session())
    call.assert_awaited_once_with(ids, approval.id)
    outcome.assert_awaited_once()
    assert outcome.await_args.args[1] == "success" and outcome.await_args.args[3]["slm_rewritten"] == 2


@pytest.mark.asyncio
async def test_a_refused_approval_never_reaches_the_slm() -> None:
    approval = _approval([uuid.uuid4()])
    approval.status = ApprovalStatus.PENDING.value
    call = AsyncMock()
    with patch.object(action, "request_slm_rewrite", call), pytest.raises(Exception):
        await action.execute_legacy_email_rewrite(approval, _session())
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_slm_failure_is_a_failed_outcome_for_the_slm_phase_and_not_swallowed() -> None:
    approval = _approval([uuid.uuid4()])
    marker, outcome = MagicMock(), AsyncMock(return_value=True)
    with (
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        patch.object(action, "request_slm_rewrite", AsyncMock(side_effect=ConnectionError("down"))),
        patch.object(action.logger, "error") as logged,
    ):
        with pytest.raises(action.SlmRewriteIncomplete):  # the dispatcher must not report the action done
            await action.execute_legacy_email_rewrite(approval, _session())
    assert outcome.await_count == 1  # ONE terminal outcome, not a backend success followed by an SLM failure
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "ConnectionError"
    assert details["phase"] == "slm" and details["error"] == "ConnectionError" and details["slm_listed"] == 1
    assert logged.called


@pytest.mark.asyncio
async def test_a_cancelled_slm_call_closes_the_attempt_once_and_propagates() -> None:
    marker, outcome = MagicMock(), AsyncMock(return_value=True)
    with (
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        patch.object(action, "request_slm_rewrite", AsyncMock(side_effect=asyncio.CancelledError())),
        pytest.raises(asyncio.CancelledError),
    ):
        await action.execute_legacy_email_rewrite(_approval([uuid.uuid4()]), _session())
    assert outcome.await_count == 1
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "CancelledError" and details["phase"] == "slm"


@pytest.mark.asyncio
async def test_a_non_mapping_slm_reply_is_one_failed_outcome() -> None:
    marker, outcome = MagicMock(), AsyncMock(return_value=True)
    with (
        patch.object(action, "record_control_outcome", outcome),
        patch.object(action, "record_control_attempt", AsyncMock(return_value=marker)),
        patch.object(action, "request_slm_rewrite", AsyncMock(return_value=None)),
        pytest.raises(action.SlmRewriteIncomplete),
    ):
        await action.execute_legacy_email_rewrite(_approval([uuid.uuid4()]), _session())
    assert outcome.await_count == 1
    linked, result, failure, details = outcome.await_args.args
    assert linked is marker and result == "failed" and failure == "InvalidSlmResponse" and details["phase"] == "slm"
