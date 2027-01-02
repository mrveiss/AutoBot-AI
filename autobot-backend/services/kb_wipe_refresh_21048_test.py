# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Re-proposing a pending knowledge wipe is recorded, keeps the requester and counts the refresher (#21048).

Fakes only: no database is touched.
"""

import types
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared.approval_four_eyes import FourEyesError
from services import kb_wipe_action as action
from services.approval_execution import set_verified_decider
from services.audit.taxonomy import AuditAction


def _pending(requester: str, channel: str):
    return types.SimpleNamespace(
        id=uuid.uuid4(),
        requested_by_agent=f"kb-wipe:{requester}",
        context={
            "action": action.ACTION,
            "requested_by": requester,
            "channel": channel,
            "plan": {"total_keys": 5, "total_vectors": 2},
        },
    )


def _session(pending):
    found = MagicMock()
    found.scalars.return_value.first.return_value = pending
    return MagicMock(execute=AsyncMock(return_value=found), commit=AsyncMock(), add=MagicMock())


def _admins(*ids):
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = [
        types.SimpleNamespace(id=i, is_platform_admin=True, is_active=True, deleted_at=None) for i in ids
    ]
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
async def test_a_refresh_is_recorded_in_a_comment_and_a_durable_audit_entry_naming_who_and_what_changed(monkeypatch):
    audit = AsyncMock(return_value=True)
    monkeypatch.setattr(action, "audit_log", audit)
    requester, refresher = str(uuid.uuid4()), str(uuid.uuid4())
    pending = _pending(requester, action.CHANNEL_API)
    session = _session(pending)

    await action.propose_kb_wipe(session, refresher, {"total_keys": 9, "total_vectors": 2})

    kwargs = audit.await_args.kwargs
    assert kwargs["durable"] is True and kwargs["user_id"] == refresher
    assert audit.await_args.args[0] == "knowledge.wipe.refresh" != AuditAction.KNOWLEDGE_WIPE.value
    assert kwargs.get("result", "success") == "success"  # the refresh succeeded; it is not a wipe outcome
    assert (audit.await_args.args[0], kwargs.get("result", "success")) != (AuditAction.KNOWLEDGE_WIPE.value, "success")
    assert kwargs["details"]["phase"] == "plan_refresh" and kwargs["details"]["refreshed_by"] == refresher
    assert kwargs["details"]["counts"] == {"total_keys": [5, 9], "total_vectors": [2, 2]}
    comment = session.add.call_args.args[0]
    assert comment.author == "system" and refresher in comment.body and "5" in comment.body and "9" in comment.body
    session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_a_refresh_says_in_its_comment_what_the_plan_deletes_and_leaves_the_text_of_the_request(monkeypatch):
    monkeypatch.setattr(action, "audit_log", AsyncMock(return_value=True))
    pending = _pending(str(uuid.uuid4()), action.CHANNEL_API)
    pending.description = "the text it was raised with"
    session = _session(pending)

    await action.propose_kb_wipe(session, str(uuid.uuid4()), {"total_keys": 9})

    assert pending.description == "the text it was raised with"
    assert action.PROPOSAL_DESCRIPTION in session.add.call_args.args[0].body


@pytest.mark.asyncio
async def test_a_refresh_keeps_the_original_requester_and_channel(monkeypatch):
    monkeypatch.setattr(action, "audit_log", AsyncMock(return_value=True))
    pending = _pending("operator", action.CHANNEL_OPERATOR)
    refresher = str(uuid.uuid4())
    await action.propose_kb_wipe(_session(pending), refresher, {"total_keys": 1, "total_vectors": 1})
    assert pending.requested_by_agent == "kb-wipe:operator"
    assert pending.context["requested_by"] == "operator" and pending.context["channel"] == action.CHANNEL_OPERATOR
    assert pending.context["refreshed_by"] == [refresher]


@pytest.mark.asyncio
async def test_a_refresh_whose_audit_entry_is_lost_leaves_the_plan_unchanged(monkeypatch):
    monkeypatch.setattr(action, "audit_log", AsyncMock(return_value=False))
    pending = _pending(str(uuid.uuid4()), action.CHANNEL_API)
    session = _session(pending)
    with pytest.raises(RuntimeError, match="plan unchanged"):
        await action.propose_kb_wipe(session, str(uuid.uuid4()), {"total_keys": 9})
    assert pending.context["plan"] == {"total_keys": 5, "total_vectors": 2} and "refreshed_by" not in pending.context
    session.commit.assert_not_awaited()


def test_only_the_plan_and_the_refresher_list_are_exempt_from_the_resubmit_freeze():
    context = {"action": action.ACTION, "channel": "api", "plan": {}, "refreshed_by": ["x"], "databases": ["knowledge"]}
    assert action._reviewed_fields(context) == {"action": action.ACTION, "channel": "api", "databases": ["knowledge"]}


@pytest.mark.asyncio
async def test_an_admin_who_refreshed_an_operator_proposal_cannot_approve_it_unflagged_with_a_second_admin(monkeypatch):
    monkeypatch.setattr(action, "audit_log", AsyncMock(return_value=True))
    me, other = uuid.uuid4(), uuid.uuid4()
    pending = _pending("operator", action.CHANNEL_OPERATOR)
    await action.propose_kb_wipe(_session(pending), str(me), {"total_keys": 1})
    set_verified_decider(pending, me)
    with pytest.raises(FourEyesError):
        await action._review_kb_wipe(pending, _admins(me, other))
    set_verified_decider(pending, other)
    assert await action._review_kb_wipe(pending, _admins(me, other)) is False
    set_verified_decider(pending, me)
    assert await action._review_kb_wipe(pending, _admins(me)) is True  # the only admin: flagged, not refused


@pytest.mark.asyncio
async def test_a_second_admin_who_refreshed_an_api_proposal_cannot_approve_it(monkeypatch):
    monkeypatch.setattr(action, "audit_log", AsyncMock(return_value=True))
    first, second = uuid.uuid4(), uuid.uuid4()
    pending = _pending(str(first), action.CHANNEL_API)
    await action.propose_kb_wipe(_session(pending), str(second), {"total_keys": 1})
    set_verified_decider(pending, second)
    with pytest.raises(FourEyesError):
        await action._review_kb_wipe(pending, _admins(first, second, uuid.uuid4()))


def test_the_description_says_the_wipe_is_platform_wide():
    assert "Platform-wide" in action.PROPOSAL_DESCRIPTION and "every organisation" in action.PROPOSAL_DESCRIPTION
    assert action.PLATFORM_WIDE_NOTE in action.PROPOSAL_DESCRIPTION


@pytest.mark.asyncio
async def test_the_pending_proposal_is_selected_for_update_so_a_decision_cannot_interleave_with_a_refresh():
    session = _session(None)
    assert await action._pending_proposal(session) is None
    query = session.execute.await_args.args[0]
    assert query._for_update_arg is not None
    assert "pending" in str(query.compile(compile_kwargs={"literal_binds": True}))
