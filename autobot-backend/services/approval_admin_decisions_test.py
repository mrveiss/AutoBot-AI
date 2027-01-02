# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Which registered actions an administrator decides (#20487)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api import approval_gates_approver
from llc.services.code_source_removal import ACTION as COMPANY_REMOVAL_RETRY
from models.approval import Approval, ApprovalStatus
from services import approval_execution
from services.ai_line_change_action import ACTION as LINE_CHANGE
from services.approval_action_facts import ACTION_FACTS
from services.approval_execution_proposer_test import registered  # noqa: F401 -- fixture
from services.approval_gate_service import ApprovalGateService
from services.project_backfill_action import ACTION as PROJECT_BACKFILL

ADMIN_ACTIONS = (
    "conversation_file_cleanup",
    "legacy_transcript_delete",
    "category_stale_ids_drop",
    "source_run_record_cleanup",
    "stamp_collection_embedding_space",
    "org_subscription_tier_drop",
    "chat_session_owner_assign",
)
#: Requests of these name the company or the person that decides them: the company's route, or their own review, asks.
DECIDED_ELSEWHERE = {COMPANY_REMOVAL_RETRY, LINE_CHANGE, PROJECT_BACKFILL}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ADMIN_ACTIONS)
async def test_an_administrator_decides_these_actions(registered, monkeypatch, action):  # noqa: F811
    monkeypatch.setattr(approval_gates_approver, "audit_log", AsyncMock(return_value=True))
    request = SimpleNamespace(id=uuid.uuid4(), status=ApprovalStatus.PENDING.value, context={"action": action})

    with pytest.raises(HTTPException) as refusal:
        await approval_gates_approver.require_action_approver_role(request, {"username": "pat", "role": "user"})

    assert refusal.value.status_code == 403
    assert request.status == ApprovalStatus.PENDING.value
    await approval_gates_approver.require_action_approver_role(request, {"username": "root", "role": "admin"})


def test_every_other_action_is_an_administrator_decision(registered):  # noqa: F811
    assert set(ADMIN_ACTIONS) <= set(registered)
    others = {action for action in ACTION_FACTS if not approval_execution.action_needs_elevated_approver(action)}
    assert others == DECIDED_ELSEWHERE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, only_id_and_status", [("conversation_file_cleanup", True), (LINE_CHANGE, True), (PROJECT_BACKFILL, False)]
)
async def test_the_global_event_of_a_request_not_everyone_sees_says_only_that_it_moved(
    registered, monkeypatch, action, only_id_and_status  # noqa: F811
):
    publish = AsyncMock()
    monkeypatch.setattr("events.bus.publish_event", publish)
    row = Approval(id=uuid.uuid4(), title="t", status="pending", context={"action": action})

    await ApprovalGateService(AsyncMock())._notify("approval_pending", row)

    channel, payload = publish.await_args.args[0], publish.await_args.kwargs["payload"]
    assert channel == "global"
    assert (payload == {"approval_id": str(row.id), "status": "pending"}) is only_id_and_status
    assert ("title" in payload) is not only_id_and_status
