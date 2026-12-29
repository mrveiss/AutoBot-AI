# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which handoff a ``handoff/to-human`` request is: for the item's agent, or by a person with none (#21645)."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.human_decider import require_interactive_human

from ..models.work_item import LLCWorkItem
from ..services.handoff import HandoffService
from ._common import moving_as
from ._handoff_identity import handing_off_agent, manages_work, member_reviewer


class HandoffToHumanRequest(BaseModel):
    reviewer_user_id: str  # who is being asked, a company member; never who is acting (#20476)
    agent_notes: Optional[str] = None


async def hand_to_reviewer(
    handoffs: HandoffService,
    session: AsyncSession,
    item: LLCWorkItem,
    current_user: Mapping[str, Any],
    body: HandoffToHumanRequest,
    company_id: str,
) -> LLCWorkItem:
    """Put *item* (already checked to be the company's) in review with the named member, for the caller to commit."""
    if item.assignee_agent_id is None:  # a person submits an item no agent holds
        require_interactive_human(current_user, "submitting work for review")
        return await handoffs.person_to_human(
            session,
            str(item.id),
            reviewer_user_id=await member_reviewer(session, company_id, body.reviewer_user_id),
            company_id=company_id,
            acting_user=moving_as(dict(current_user))["acting_user"],
            may_take_over=await manages_work(session, company_id, current_user),
            notes=body.agent_notes,
        )
    agent_id = await handing_off_agent(session, item, current_user)
    reviewer = await member_reviewer(session, company_id, body.reviewer_user_id)
    acting_user = moving_as(dict(current_user))["acting_user"]
    # handing_off_agent let only an owner, lead or admin get this far
    await handoffs.assert_may_enter_review(session, str(item.id), company_id, acting_user, may_take_over=True)
    return await handoffs.agent_to_human(
        session,
        work_item_id=str(item.id),
        agent_id=agent_id,
        reviewer_user_id=reviewer,
        company_id=company_id,
        agent_notes=body.agent_notes,
    )
