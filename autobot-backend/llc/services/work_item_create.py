# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Helpers of ``WorkItemService.create``: the goal a new item inherits, and its activity row (#20101)."""

from __future__ import annotations

import uuid
from typing import Any, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import ActivityEventType, WorkItemPriority, WorkItemType
from ..models.work_item import LLCWorkItem
from .actor import audit, resolve_actor
from .work_item_approval_categories import validated_approval_categories
from .work_item_own_task import create_assignee_type


def resolve_goal_id(goal_id: Optional[str], parent: Optional[LLCWorkItem]) -> Optional[uuid.UUID]:
    """The given goal, else the parent's (GH#6469)."""
    if goal_id:
        return uuid.UUID(goal_id)
    return parent.goal_id if parent is not None else None


def _uuid(value: Optional[str]) -> Optional[uuid.UUID]:
    return uuid.UUID(value) if value else None


def build_item(
    company_id: str,
    type: WorkItemType,
    title: str,
    identifier: str,
    goal_id: Optional[uuid.UUID],
    *,
    description: Optional[str],
    acceptance_criteria: Optional[List[str]],
    priority: WorkItemPriority,
    story_points: Optional[int],
    parent_id: Optional[str],
    project_id: Optional[str],
    sprint_id: Optional[str],
    assignee_agent_id: Optional[str],
    assignee_user_id: Optional[str],
    created_by_agent_id: Optional[str],
    created_by_user_id: Optional[str],
    labels: Optional[List[str]],
    requires_approval_before: Optional[List[str]],
) -> LLCWorkItem:
    """The new ``LLCWorkItem`` row, ids parsed from the strings a caller passes (``WorkItemService.create``)."""
    return LLCWorkItem(
        id=uuid.uuid4(),
        company_id=uuid.UUID(company_id),
        type=type,
        title=title,
        description=description,
        acceptance_criteria=acceptance_criteria,
        priority=priority,
        story_points=story_points,
        identifier=identifier,
        parent_id=_uuid(parent_id),
        project_id=_uuid(project_id),
        sprint_id=_uuid(sprint_id),
        goal_id=goal_id,
        assignee_agent_id=_uuid(assignee_agent_id),
        assignee_user_id=_uuid(assignee_user_id),
        assignee_type=create_assignee_type(assignee_user_id, assignee_agent_id),
        created_by_agent_id=_uuid(created_by_agent_id),
        created_by_user_id=_uuid(created_by_user_id),
        labels=labels or [],
        requires_approval_before=validated_approval_categories(requires_approval_before),
    )


async def audit_created(log: Any, session: AsyncSession, item: LLCWorkItem, actor_user_id: Optional[str]) -> None:
    """Write ``work_item.created`` in the create's transaction; a failed write fails the create.

    The actor is *actor_user_id* when the caller names one, else the item's creator (user, then agent);
    with neither it is the system's act. An import names the user who ran it (``actor_user_id``).
    """
    who = resolve_actor(
        agent_id=str(item.created_by_agent_id) if item.created_by_agent_id else None,
        user_id=actor_user_id or (str(item.created_by_user_id) if item.created_by_user_id else None),
    )
    await audit(
        log,
        session,
        company_id=str(item.company_id),
        actor_type=who.type,
        actor_id=who.id,
        event_type=ActivityEventType.WORK_ITEM_CREATED,
        entity_type="work_item",
        entity_id=str(item.id),
        after={"identifier": item.identifier, "type": item.type.value, "title": item.title},
        metadata=who.metadata(),
    )
