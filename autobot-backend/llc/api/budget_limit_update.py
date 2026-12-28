# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audited limit change behind ``PATCH /budget/{agent_id}/limit`` (#20101)."""

from typing import Any, Dict

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from llc.api._common import acting_user_id
from llc.models.budget import LLCAgentBudget
from llc.services.accessors import get_budget_service
from llc.services.budget import limit_snapshot


async def apply_limit_update(
    session: AsyncSession, row: LLCAgentBudget, agent_id: str, values: Dict[str, Any], current_user: dict
) -> None:
    """Apply the limit change and audit it, with the before/after snapshots, in the caller's transaction."""
    before = limit_snapshot(row)
    await session.execute(
        update(LLCAgentBudget)
        .where(
            LLCAgentBudget.agent_id == agent_id,
            LLCAgentBudget.company_id == row.company_id,
        )
        .values(**values)
    )
    await session.refresh(row)
    await get_budget_service().audit_limit_update(session, row, before, acting_user_id(current_user))
