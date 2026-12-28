# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# flake8: noqa: F811 -- fixtures imported from the #21586 batch are re-bound as parameters
"""No path moves a work item into review without a named reviewer (#21645).

Real services and a real in-memory database (the fixtures of the #21586 batch); only what leaves the process is faked.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from llc.adapters import heartbeat_prompt
from llc.models.activity import LLCActivityLog
from llc.models.enums import ActivityEventType, MembershipRole, WorkItemStatus, WorkItemType
from llc.models.membership import LLCCompanyMembership
from llc.models.review_gate import LLCReviewGatePolicy
from llc.models.work_item import LLCWorkItem
from llc.services.board import BoardService
from llc.services.handoff import HandoffService
from llc.services.work_item_gated_done import ReviewRefused
from llc.services.work_item_import import REASON_REVIEW_UNNAMED, restorable
from llc.services.work_item_own_task import locked_item_query
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness
from llc.tests.test_review_handoff_batch_21586 import effects  # noqa: F401 -- autouse fixture
from llc.tests.test_review_handoff_batch_21586 import factory  # noqa: F401 -- fixture
from llc.tests.test_review_handoff_batch_21586 import (
    _COMPANY,
    _ITEM,
    _NODE,
    _REVIEWER,
    _STRANGER,
    _actions,
    _agent_sets,
    _post,
    _row,
    _seed,
    _settle,
    _snapshot,
)

pytestmark = pytest.mark.asyncio

_OUTSIDER = uuid.UUID("8b9c0d1e-2f3a-4b4c-9d5e-7f8091a2b3c4")
_REVIEW = {"status": "in_review"}
_NAMED = {"reviewer_user_id": str(_REVIEWER)}


@pytest.mark.parametrize("holder", [_STRANGER, _REVIEWER], ids=["someone-elses-task", "own-task"])
async def test_a_move_into_review_with_no_reviewer_is_refused(factory, holder) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=holder)
    before = await _snapshot(factory)

    response = await _post(factory, _REVIEWER, "transition", _REVIEW)

    assert response.status_code == 409, response.text
    assert await _snapshot(factory) == before


async def test_an_agent_cannot_move_its_item_into_review_with_no_reviewer(factory) -> None:  # noqa: ANN001
    await _seed(factory)

    with pytest.raises(HTTPException) as refused:
        await _agent_sets(_ITEM, "in_review")

    assert refused.value.status_code == 409
    assert "A person must hand it off." in refused.value.detail
    assert (await _row(factory)).status == WorkItemStatus.IN_PROGRESS
    assert (await _agent_sets(_ITEM, "blocked"))["status"] == "blocked"


@pytest.mark.parametrize("field", ["reviewer_user_id", "created_by_user_id"], ids=["stored", "creator"])
async def test_an_agents_ask_for_review_is_handed_to_a_named_reviewer(factory, field) -> None:  # noqa: ANN001
    await _seed(factory)  # a type no policy gates
    async with factory() as session:
        await session.execute(update(LLCWorkItem).values(**{field: _REVIEWER}))
        await session.commit()

    assert (await _agent_sets(_ITEM, "in_review"))["status"] == "in_review"

    row = await _row(factory)
    assert (row.reviewer_user_id, row.assignee_user_id, row.assignee_agent_id) == (_REVIEWER, _REVIEWER, None)


async def test_a_move_checks_the_reviewers_policy_role(factory) -> None:  # noqa: ANN001
    await _seed(factory, type_=WorkItemType.BUG, agent=None, user=_STRANGER, reviewer=_REVIEWER)
    async with factory() as session:
        session.add(
            LLCReviewGatePolicy(
                company_id=_COMPANY,
                item_type=WorkItemType.BUG,
                requires_human_review=True,
                reviewer_role="admin",
                requires_cross_vendor_review=False,
            )
        )
        await session.commit()

    response = await _post(factory, _STRANGER, "transition", _REVIEW)

    assert response.status_code == 409, response.text
    assert "'admin'" in response.json()["detail"]


async def test_a_reviewer_who_left_the_company_can_be_replaced(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, status=WorkItemStatus.IN_REVIEW, reviewer=_OUTSIDER)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 200, response.text
    assert (await _row(factory)).reviewer_user_id == _REVIEWER


async def test_a_locked_read_sees_what_was_committed_since_the_item_was_loaded(factory) -> None:  # noqa: ANN001
    await _seed(factory)
    async with factory() as first:
        held = (await first.execute(select(LLCWorkItem).where(LLCWorkItem.id == _ITEM))).scalar_one()
        async with factory() as second:
            await second.execute(update(LLCWorkItem).values(status=WorkItemStatus.DONE))
            await second.commit()

        read = (await first.execute(locked_item_query(str(_ITEM), _COMPANY))).scalar_one()

        assert (read is held, read.status) == (True, WorkItemStatus.DONE)


async def test_a_handoff_outside_move_item_is_announced_on_the_items_board() -> None:
    column = SimpleNamespace(id=uuid.uuid4(), status_filter=["in_review"])
    board = SimpleNamespace(id=uuid.uuid4(), project_id=uuid.uuid4(), sprint_id=None, type="kanban", columns=[column])
    item = SimpleNamespace(
        id=_ITEM, company_id=_COMPANY, project_id=board.project_id, sprint_id=None, status=WorkItemStatus.IN_REVIEW
    )
    boards, shown = MagicMock(), MagicMock()
    boards.scalars.return_value.all.return_value = [board]
    shown.scalar_one_or_none.return_value = _ITEM
    session = AsyncMock(spec=AsyncSession)
    session.execute.side_effect = [boards, shown]
    service = BoardService()

    with patch.object(service, "_publish_board_event", new=AsyncMock()) as publish:
        await service.announce_item(session, item, None)

    publish.assert_awaited_once_with(str(board.id), "llc:board_updated", str(_ITEM), str(column.id), "in_review", None)


async def test_a_move_into_review_with_a_member_reviewer_is_allowed(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, reviewer=_REVIEWER)

    response = await _post(factory, _STRANGER, "transition", _REVIEW)

    assert response.status_code == 200, response.text
    assert (await _row(factory)).status == WorkItemStatus.IN_REVIEW


async def test_a_reviewer_who_is_not_a_member_does_not_count(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, reviewer=_OUTSIDER)

    response = await _post(factory, _STRANGER, "transition", _REVIEW)

    assert response.status_code == 409, response.text
    assert (await _row(factory)).status == WorkItemStatus.IN_PROGRESS


async def test_an_item_cannot_be_created_in_review(factory) -> None:  # noqa: ANN001
    async with factory() as session:
        project_id = await harness.seed_project(session, str(_COMPANY))
        with pytest.raises(ReviewRefused) as refused:
            await WorkItemService().create(
                session,
                company_id=str(_COMPANY),
                type=WorkItemType.TASK,
                title="restored",
                project_id=project_id,
                status=WorkItemStatus.IN_REVIEW,
            )
        await session.rollback()

    assert refused.value.reason == ReviewRefused.REVIEWER_NOT_NAMED
    async with factory() as session:
        assert (await session.execute(select(LLCWorkItem))).first() is None


async def test_an_imported_item_in_review_is_restored_as_in_progress() -> None:
    clean, dropped = restorable({"title": "t", "status": "in_review"}, {"agents": {}, "users": set()})

    assert clean["status"] == "in_progress"
    assert dropped == [("status", REASON_REVIEW_UNNAMED)]


@pytest.mark.parametrize("holder", [None, _STRANGER], ids=["unassigned", "held-by-a-person"])
async def test_a_person_submits_an_item_no_agent_holds(factory, holder) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=holder)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 200, response.text
    row = await _row(factory)
    assert (row.status, row.reviewer_user_id, row.assignee_user_id) == (
        WorkItemStatus.IN_REVIEW,
        _REVIEWER,
        _REVIEWER,
    )
    assert ActivityEventType.WORK_ITEM_HANDOFF.value in await _actions(factory)


async def test_submitting_a_claimed_item_drops_the_claim_fence(factory, effects) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER)

    await _post(factory, _STRANGER, "handoff/to-human", _NAMED)
    await _settle()

    assert effects.human_fence.await_args.args[2] == f"user:{_STRANGER}"


async def test_an_item_in_review_with_no_reviewer_can_be_given_one(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, status=WorkItemStatus.IN_REVIEW)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 200, response.text
    assert (await _row(factory)).reviewer_user_id == _REVIEWER


async def test_a_holder_cannot_swap_out_the_reviewer_of_an_item_in_review(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, status=WorkItemStatus.IN_REVIEW, reviewer=_REVIEWER)

    response = await _post(factory, _STRANGER, "handoff/to-human", {"reviewer_user_id": str(_STRANGER)})

    assert response.status_code == 409, response.text
    assert (await _row(factory)).reviewer_user_id == _REVIEWER


async def test_a_person_cannot_submit_from_a_status_the_move_rules_forbid(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, status=WorkItemStatus.BACKLOG)  # not the caller's own task

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 409, response.text
    assert (await _row(factory)).status == WorkItemStatus.BACKLOG


@pytest.mark.parametrize("status", [WorkItemStatus.DONE, WorkItemStatus.CANCELLED])
async def test_a_finished_item_is_not_handed_into_review(factory, status) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER, status=status)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 409, response.text
    assert (await _row(factory)).status == status


def test_the_heartbeat_prompt_sends_done_not_in_review() -> None:
    assert "in_review" not in heartbeat_prompt._HOW
    assert "Send `done` when the work is finished" in heartbeat_prompt._HOW


async def test_a_plain_member_cannot_submit_an_item_another_person_claimed(factory) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER)
    before = await _snapshot(factory)

    response = await _post(factory, _REVIEWER, "handoff/to-human", _NAMED)

    assert response.status_code == 409, response.text
    assert "Another person has claimed this work item" in response.json()["detail"]
    assert await _snapshot(factory) == before


@pytest.mark.parametrize("role", [MembershipRole.OWNER, MembershipRole.LEAD, MembershipRole.ADMIN])
async def test_an_owner_lead_or_admin_submits_another_persons_item(factory, role) -> None:  # noqa: ANN001
    await _seed(factory, agent=None, user=_STRANGER)
    async with factory() as session:
        await session.execute(
            update(LLCCompanyMembership).where(LLCCompanyMembership.user_id == _REVIEWER).values(role=role)
        )
        await session.commit()

    response = await _post(factory, _REVIEWER, "handoff/to-human", _NAMED)

    assert response.status_code == 200, response.text
    assert (await _row(factory)).status == WorkItemStatus.IN_REVIEW


@pytest.mark.parametrize("status", [WorkItemStatus.BACKLOG, WorkItemStatus.READY])
async def test_an_agents_card_cannot_skip_to_review(factory, status) -> None:  # noqa: ANN001
    await _seed(factory, status=status)
    async with factory() as session:  # an owner may hand an agent's item off; the status rules still hold
        await session.execute(
            update(LLCCompanyMembership)
            .where(LLCCompanyMembership.user_id == _STRANGER)
            .values(role=MembershipRole.OWNER)
        )
        await session.commit()

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 409, response.text
    assert (await _row(factory)).status == status


async def _give_role(factory, user: uuid.UUID, role: MembershipRole) -> None:  # noqa: ANN001
    async with factory() as session:
        await session.execute(
            update(LLCCompanyMembership).where(LLCCompanyMembership.user_id == user).values(role=role)
        )
        await session.commit()


@pytest.mark.parametrize("agent", [_NODE, None], ids=["agent-held", "unassigned"])
async def test_a_manager_hands_a_blocked_item_straight_to_a_reviewer(factory, agent) -> None:  # noqa: ANN001
    """Blocked is allowed: the heartbeat prompt tells an agent to set it exactly when a person must hand off."""
    await _seed(factory, agent=agent, status=WorkItemStatus.BLOCKED)
    await _give_role(factory, _STRANGER, MembershipRole.LEAD)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == 200, response.text
    assert (await _row(factory)).status == WorkItemStatus.IN_REVIEW


@pytest.mark.parametrize(("agent", "code"), [(_NODE, 403), (None, 409)], ids=["agent-held", "unassigned"])
async def test_a_plain_member_cannot_hand_off_a_blocked_item_of_others(factory, agent, code) -> None:  # noqa: ANN001
    await _seed(factory, agent=agent, status=WorkItemStatus.BLOCKED)

    response = await _post(factory, _STRANGER, "handoff/to-human", _NAMED)

    assert response.status_code == code, response.text
    assert (await _row(factory)).status == WorkItemStatus.BLOCKED


@pytest.mark.parametrize("held_by", ["agent", "person"])
async def test_a_manager_replaces_a_current_reviewer_and_it_is_audited(factory, held_by) -> None:  # noqa: ANN001
    agent, user = (_NODE, None) if held_by == "agent" else (None, _REVIEWER)
    await _seed(factory, agent=agent, user=user, status=WorkItemStatus.IN_REVIEW, reviewer=_REVIEWER)
    await _give_role(factory, _STRANGER, MembershipRole.ADMIN)

    response = await _post(factory, _STRANGER, "handoff/to-human", {"reviewer_user_id": str(_STRANGER)})

    assert response.status_code == 200, response.text
    assert (await _row(factory)).reviewer_user_id == _STRANGER
    if held_by == "agent":  # that writer is faked by the fixtures: the new reviewer is what it was given
        assert HandoffService._record_a2h_activity.await_args.args[3] == str(_STRANGER)
        return
    async with factory() as session:
        query = select(LLCActivityLog).where(LLCActivityLog.action == ActivityEventType.WORK_ITEM_HANDOFF.value)
        record = (await session.execute(query)).scalar_one()
    assert record.before_state == {"reviewer_user_id": str(_REVIEWER)}
    assert record.after_state["reviewer_user_id"] == str(_STRANGER)


@pytest.mark.parametrize(("held_by", "code"), [("agent", 403), ("person", 409)])
async def test_a_plain_member_cannot_replace_a_current_reviewer(factory, held_by, code) -> None:  # noqa: ANN001
    agent, user = (_NODE, None) if held_by == "agent" else (None, _REVIEWER)
    await _seed(factory, agent=agent, user=user, status=WorkItemStatus.IN_REVIEW, reviewer=_REVIEWER)

    response = await _post(factory, _STRANGER, "handoff/to-human", {"reviewer_user_id": str(_STRANGER)})

    assert response.status_code == code, response.text
    assert (await _row(factory)).reviewer_user_id == _REVIEWER
