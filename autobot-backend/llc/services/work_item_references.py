# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The sprint and the goal a write names must belong to the company of the row that names them (#23960).

A reference a caller gives is refused when it is not the company's: 404, the same answer as for one that does
not exist, and nothing is written. A goal the system copies from another row (a parent, a stuck item) is not the
caller's mistake, so a wrong one stored earlier is left out instead: it does not spread and it stops no write.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.goal import LLCGoal
from ..models.sprint import LLCSprint
from ..models.work_item import LLCWorkItem
from .delete_guard import load_in_org
from .goal_lineage_cache import forget_lineages_after_commit


async def require_company_sprint(session: AsyncSession, company_id: object, sprint_id: object) -> uuid.UUID:
    """*sprint_id* when it is the company's, else 404. It cannot be deleted until the caller's write commits."""
    wanted = uuid.UUID(str(sprint_id))
    await load_in_org(session, LLCSprint, wanted, uuid.UUID(str(company_id)), "Sprint", lock="keep")
    return wanted


async def require_company_goal(session: AsyncSession, company_id: object, goal_id: object) -> uuid.UUID:
    """The same for a goal, whose ``company_id`` column is text."""
    wanted = uuid.UUID(str(goal_id))
    await load_in_org(session, LLCGoal, wanted, str(company_id), "Goal", lock="keep")
    return wanted


async def own_goal_or_none(
    session: AsyncSession, company_id: object, goal_id: Optional[uuid.UUID]
) -> Optional[uuid.UUID]:
    """A goal copied from another row: *goal_id* when it is the company's, else None."""
    if goal_id is None:
        return None
    own = select(LLCGoal.id).where(LLCGoal.id == goal_id, LLCGoal.company_id == str(company_id))
    return goal_id if (await session.execute(own)).scalar_one_or_none() is not None else None


async def goal_for_new_item(
    session: AsyncSession, company_id: str, goal_id: Optional[str], parent: Optional[LLCWorkItem]
) -> Optional[uuid.UUID]:
    """The given goal, else the parent's (GH#6469)."""
    if goal_id:
        return await require_company_goal(session, company_id, goal_id)
    return await own_goal_or_none(session, company_id, parent.goal_id if parent is not None else None)


async def check_changed_references(session: AsyncSession, item: LLCWorkItem, fields: Dict[str, Any]) -> None:
    """Check the sprint and goal an update names; the parsed ids replace the given ones in *fields*.

    Call it before the item changes, so a refused update leaves the loaded row as it was.
    """
    if fields.get("sprint_id"):
        fields["sprint_id"] = await require_company_sprint(session, item.company_id, fields["sprint_id"])
    if fields.get("goal_id"):
        fields["goal_id"] = await require_company_goal(session, item.company_id, fields["goal_id"])
    if "goal_id" in fields:  # #13803: a relink or unlink makes the cached chain wrong
        forget_lineages_after_commit(session, (str(item.id), str(item.company_id)))
