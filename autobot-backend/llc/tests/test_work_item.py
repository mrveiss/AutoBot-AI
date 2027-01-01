# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for LLC WorkItemService CRUD and status transitions (GH#8213)."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.models.enums import AssigneeType, WorkItemPriority, WorkItemStatus, WorkItemType
from llc.models.work_item import LLCWorkItem
from llc.services.work_item_gated_done import DoneGate
from llc.services.work_item_service import (
    InvalidTransition,
    WorkItemService,
)

PROJECT_ID = uuid.uuid4()  # the project every work item must belong to (#18978)


def _make_item(**kwargs) -> LLCWorkItem:
    defaults = {
        "id": uuid.uuid4(),
        "company_id": uuid.uuid4(),
        "identifier": "WI-001",
        "type": WorkItemType.TASK,
        "title": "Test task",
        "status": WorkItemStatus.BACKLOG,
        "priority": WorkItemPriority.MEDIUM,
        "version": 1,
        "labels": [],
        "parent_id": None,
        "project_id": PROJECT_ID,
        "checkout_run_id": None,
        "checkout_locked_at": None,
        "assignee_agent_id": None,
        "assignee_user_id": None,
        "assignee_type": None,
        "started_at": None,
        "completed_at": None,
        "cancelled_at": None,
        "created_at": None,
        "updated_at": None,
    }
    defaults.update(kwargs)
    item = MagicMock(spec=LLCWorkItem)
    for k, v in defaults.items():
        setattr(item, k, v)
    return item


@pytest.fixture
def service():
    return WorkItemService()


@pytest.fixture
def mock_session():
    session = AsyncMock()
    session.flush = AsyncMock()
    session.add = MagicMock()
    # AsyncMock.return_value defaults to AsyncMock; use a plain MagicMock so
    # synchronous methods like scalar_one_or_none() return values, not coroutines.
    _db_result = MagicMock()
    session.execute = AsyncMock(return_value=_db_result)
    session._db_result = _db_result
    return session


class TestCreate:
    async def test_create_sets_identifier_and_flushes(self, service, mock_session):
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-1")):
            mock_session.flush = AsyncMock()
            # session.add captures the item
            captured = {}

            def _add(obj):
                captured["item"] = obj

            mock_session.add.side_effect = _add
            item = await service.create(
                mock_session,
                company_id=str(uuid.uuid4()),
                type=WorkItemType.TASK,
                title="My task",
                project_id=str(PROJECT_ID),
                priority=WorkItemPriority.HIGH,
            )
        assert item.identifier == "PRJ-1"
        assert item.title == "My task"
        assert item.priority == WorkItemPriority.HIGH
        # The item, then its work_item.created activity row (#20101), both added to the one transaction.
        assert [c.args[0] for c in mock_session.add.call_args_list][0] is item
        assert len(mock_session.add.call_args_list) == 2
        assert mock_session.flush.await_count == 2

    async def test_create_sets_parent_id(self, service, mock_session):
        parent_id = str(uuid.uuid4())
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-2")):
            with patch.object(service, "get", new=AsyncMock(return_value=_make_item(id=uuid.UUID(parent_id)))):
                item = await service.create(
                    mock_session,
                    company_id=str(uuid.uuid4()),
                    type=WorkItemType.SUBTASK,
                    title="Child",
                    project_id=str(PROJECT_ID),
                    parent_id=parent_id,
                )
        assert str(item.parent_id) == parent_id

    async def test_create_inherits_goal_id_from_parent(self, service, mock_session):
        """Sub-task inherits parent's goal_id when none is explicitly provided (GH#6469)."""
        parent_id = str(uuid.uuid4())
        inherited_goal_id = uuid.uuid4()
        parent_item = _make_item(goal_id=inherited_goal_id)
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-3")):
            with patch.object(service, "get", new=AsyncMock(return_value=parent_item)):
                item = await service.create(
                    mock_session,
                    company_id=str(uuid.uuid4()),
                    type=WorkItemType.SUBTASK,
                    title="Child with inherited goal",
                    project_id=str(PROJECT_ID),
                    parent_id=parent_id,
                )
        assert item.goal_id == inherited_goal_id

    async def test_create_explicit_goal_id_overrides_parent(self, service, mock_session):
        """Explicit goal_id takes precedence over parent's goal_id (GH#6469)."""
        parent_id = str(uuid.uuid4())
        explicit_goal_id = str(uuid.uuid4())
        parent_item = _make_item(goal_id=uuid.uuid4())
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-4")):
            with (
                patch.object(service, "get", new=AsyncMock(return_value=parent_item)),
                # whether it is the company's goal: test_company_references_23960.py
                patch("llc.services.work_item_references.load_in_org", new=AsyncMock()),
            ):
                item = await service.create(
                    mock_session,
                    company_id=str(uuid.uuid4()),
                    type=WorkItemType.SUBTASK,
                    title="Child with explicit goal",
                    project_id=str(PROJECT_ID),
                    parent_id=parent_id,
                    goal_id=explicit_goal_id,
                )
        assert str(item.goal_id) == explicit_goal_id

    async def test_create_no_goal_when_parent_has_none(self, service, mock_session):
        """No goal_id is set when parent work item also has no goal (GH#6469)."""
        parent_id = str(uuid.uuid4())
        parent_item = _make_item(goal_id=None)
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-5")):
            with patch.object(service, "get", new=AsyncMock(return_value=parent_item)):
                item = await service.create(
                    mock_session,
                    company_id=str(uuid.uuid4()),
                    type=WorkItemType.SUBTASK,
                    title="Child without goal",
                    project_id=str(PROJECT_ID),
                    parent_id=parent_id,
                )
        assert item.goal_id is None

    async def test_create_with_assignee_agent_id_sets_assignee_type_agent(self, service, mock_session):
        """GH#13937 review finding: create() must derive assignee_type — a
        creation-time assignee id must not land with a NULL discriminator
        (the live liveness_monitor.py recovery-item path relies on this).
        """
        agent_id = str(uuid.uuid4())
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-6")):
            item = await service.create(
                mock_session,
                company_id=str(uuid.uuid4()),
                type=WorkItemType.BUG,
                title="Recovery item",
                project_id=str(PROJECT_ID),
                assignee_agent_id=agent_id,
            )
        assert item.assignee_type == AssigneeType.AGENT.value
        assert str(item.assignee_agent_id) == agent_id

    async def test_create_with_assignee_user_id_sets_assignee_type_user(self, service, mock_session):
        """GH#13937 review finding: same derivation for the human branch."""
        user_id = str(uuid.uuid4())
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-7")):
            item = await service.create(
                mock_session,
                company_id=str(uuid.uuid4()),
                type=WorkItemType.TASK,
                title="Assigned to human",
                project_id=str(PROJECT_ID),
                assignee_user_id=user_id,
            )
        assert item.assignee_type == AssigneeType.USER.value
        assert str(item.assignee_user_id) == user_id

    async def test_create_without_assignee_leaves_assignee_type_none(self, service, mock_session):
        """No assignee supplied → discriminator stays NULL (unassigned, not a typed guess)."""
        with patch.object(service, "_next_identifier", new=AsyncMock(return_value="PRJ-8")):
            item = await service.create(
                mock_session,
                company_id=str(uuid.uuid4()),
                type=WorkItemType.TASK,
                title="Unassigned",
                project_id=str(PROJECT_ID),
            )
        assert item.assignee_type is None


class TestStatusTransitions:
    async def test_valid_backlog_to_ready(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.BACKLOG)
        mock_session._db_result.scalar_one_or_none.return_value = item
        result = await service.transition_status(
            mock_session, str(item.id), WorkItemStatus.READY, company_id=str(item.company_id)
        )
        assert result.status == WorkItemStatus.READY

    async def test_valid_in_progress_to_done(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.IN_PROGRESS)
        mock_session._db_result.scalar_one_or_none.return_value = item
        ungated = DoneGate(review_gate_svc=AsyncMock(requires_review=AsyncMock(return_value=(False, None))))
        result = await service.transition_status(
            mock_session, str(item.id), WorkItemStatus.DONE, done_gate=ungated, company_id=str(item.company_id)
        )
        assert result.status == WorkItemStatus.DONE
        assert result.completed_at is not None

    async def test_invalid_done_to_backlog_raises(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.DONE)
        mock_session._db_result.scalar_one_or_none.return_value = item
        with pytest.raises(InvalidTransition):
            await service.transition_status(
                mock_session, str(item.id), WorkItemStatus.BACKLOG, company_id=str(item.company_id)
            )

    async def test_invalid_cancelled_to_in_progress_raises(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.CANCELLED)
        mock_session._db_result.scalar_one_or_none.return_value = item
        with pytest.raises(InvalidTransition):
            await service.transition_status(
                mock_session, str(item.id), WorkItemStatus.IN_PROGRESS, company_id=str(item.company_id)
            )

    async def test_not_found_raises_value_error(self, service, mock_session):
        mock_session.execute.return_value.scalar_one_or_none.return_value = None
        with pytest.raises(ValueError, match="not found"):
            await service.transition_status(
                mock_session, str(uuid.uuid4()), WorkItemStatus.READY, company_id=str(uuid.uuid4())
            )

    async def test_transition_to_cancelled_sets_cancelled_at(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.IN_PROGRESS)
        mock_session._db_result.scalar_one_or_none.return_value = item
        result = await service.transition_status(
            mock_session, str(item.id), WorkItemStatus.CANCELLED, company_id=str(item.company_id)
        )
        assert result.cancelled_at is not None

    async def test_version_bumped_on_every_transition(self, service, mock_session):
        item = _make_item(status=WorkItemStatus.BACKLOG, version=3)
        mock_session._db_result.scalar_one_or_none.return_value = item
        await service.transition_status(
            mock_session, str(item.id), WorkItemStatus.READY, company_id=str(item.company_id)
        )
        assert item.version == 4


class TestUpdateAssigneeType:
    """GH#13937: ``assignee_type`` must be validated through ``AssigneeType`` —
    an invalid discriminator is rejected rather than silently stored.
    """

    async def test_valid_assignee_type_is_stored(self, service, mock_session):
        item = _make_item()
        mock_session._db_result.scalar_one_or_none.return_value = item
        result = await service.update(
            mock_session, str(item.id), assignee_type="agent", company_id=str(item.company_id)
        )
        assert result.assignee_type == AssigneeType.AGENT.value

    async def test_invalid_assignee_type_is_rejected(self, service, mock_session):
        """A typo'd/unknown discriminator must raise, not land in the DB."""
        item = _make_item()
        mock_session._db_result.scalar_one_or_none.return_value = item
        with pytest.raises(ValueError, match="not a valid AssigneeType"):
            await service.update(mock_session, str(item.id), assignee_type="bogus", company_id=str(item.company_id))
        # The bad value must never have reached the model instance.
        assert item.assignee_type is None

    async def test_assignee_type_derived_from_assignee_user_id(self, service, mock_session):
        item = _make_item()
        mock_session._db_result.scalar_one_or_none.return_value = item
        user_id = str(uuid.uuid4())
        result = await service.update(
            mock_session, str(item.id), assignee_user_id=user_id, company_id=str(item.company_id)
        )
        assert result.assignee_type == AssigneeType.USER.value

    async def test_assignee_type_derived_from_assignee_agent_id(self, service, mock_session):
        item = _make_item()
        mock_session._db_result.scalar_one_or_none.return_value = item
        agent_id = str(uuid.uuid4())
        result = await service.update(
            mock_session, str(item.id), assignee_agent_id=agent_id, company_id=str(item.company_id)
        )
        assert result.assignee_type == AssigneeType.AGENT.value


class TestListByProject:
    async def test_returns_all_for_company(self, service, mock_session):
        items = [_make_item(), _make_item()]
        mock_session._db_result.scalars.return_value.all.return_value = items
        result = await service.list_by_project(mock_session, company_id=str(uuid.uuid4()))
        assert len(result) == 2


# ------------------------------------------------- get() id handling (#13756)


@pytest.mark.asyncio
async def test_get_accepts_uuid_work_item_id() -> None:
    """#13704's ``uuid.UUID(work_item_id)`` raised AttributeError on a UUID.

    The heartbeat context path holds an already-parsed ``UUID``, so an
    unconditional re-parse turned every call into a 500.
    """
    item = _make_item()
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = item
    session.execute.return_value = result

    fetched = await WorkItemService().get(session, item.id, company_id=str(item.company_id))

    assert fetched is item


@pytest.mark.asyncio
async def test_get_scopes_by_company() -> None:
    """The company filter reaches the query, not just the signature."""
    item = _make_item()
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = item
    session.execute.return_value = result

    await WorkItemService().get(session, item.id, company_id=str(item.company_id))

    rendered = str(session.execute.await_args.args[0])
    assert "llc_work_items.company_id =" in rendered
