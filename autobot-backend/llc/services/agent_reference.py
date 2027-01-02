# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a message to a person names an agent: its name, with the id second (#20519)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.agent_org import AgentOrgNode


async def agent_reference(session: AsyncSession, company_id: Any, agent_ref: Any) -> str:
    """``Name (ref)`` for the company's agent with this slug or node id; the bare ref when none has it."""
    ref = str(agent_ref)
    try:
        company = uuid.UUID(str(company_id))
    except ValueError:
        return ref  # a malformed company id holds no agent
    match = AgentOrgNode.agent_id == ref
    try:
        match = or_(match, AgentOrgNode.id == uuid.UUID(ref))
    except ValueError:
        pass  # a slug, not a node id
    result = await session.execute(select(AgentOrgNode.name).where(AgentOrgNode.company_id == company, match).limit(1))
    name = result.scalar_one_or_none()
    return f"{name} ({ref})" if isinstance(name, str) and name else ref


async def held_by(session: AsyncSession, company_id: Any, item_id: Any, verb: str, holder: str) -> str:
    """The refusal naming who holds an item; *holder* is worded as by ``other_checkout_holder``."""
    kind, _, ref = holder.partition(" ")
    if kind == "agent":
        holder = f"agent {await agent_reference(session, company_id, ref)}"
    return f"Work item {item_id} {verb} by {holder}"
