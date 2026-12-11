# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Helpers of ``WorkItemService.create``: the goal a new item inherits, and its activity row (#20101)."""

from __future__ import annotations

import uuid
from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import ActivityEventType
from ..models.work_item import LLCWorkItem
from .actor import audit, resolve_actor


def resolve_goal_id(goal_id: Optional[str], parent: Optional[LLCWorkItem]) -> Optional[uuid.UUID]:
    """The given goal, else the parent's (GH#6469)."""
    if goal_id:
        return uuid.UUID(goal_id)
    return parent.goal_id if parent is not None else None


async def audit_created(log: Any, session: AsyncSession, item: LLCWorkItem, actor_user_id: Optional[str]) -> None:
    """Write ``work_item.created`` in the create's transaction; a failed write fails the create.

    The actor is *actor_user_id* when the caller names one, else the item's creator (user, then agent);
    with neither it is the system's act (an import, which records existing work).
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
