# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The names of the people and agents that work items are assigned to (#15431).

One query for the people and one for the agents, however many items are asked about. Both are scoped to
the company: an id that names no current member, or no agent of this company, gets no name. A member who
may no longer be given work keeps theirs, as in the members list (#13956).
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.agent_org import AgentOrgNode

from ..models.enums import AssigneeType
from ..scheduler.dispatch_gate import as_uuid
from .member_standing import member_people

_PERSON = AssigneeType.USER.value
_AGENT = AssigneeType.AGENT.value


def assignee_ref(item: Any) -> Optional[Tuple[str, uuid.UUID]]:
    """``(kind, id)`` of who *item* is assigned to, or ``None`` for an unassigned item."""
    if item.assignee_type == _PERSON and item.assignee_user_id:
        kind, raw = _PERSON, item.assignee_user_id
    elif item.assignee_type == _AGENT and item.assignee_agent_id:
        kind, raw = _AGENT, item.assignee_agent_id
    else:
        return None
    ref = as_uuid(raw)  # an item updated in this session still holds the request's string
    return None if ref is None else (kind, ref)


async def _agent_names(session: AsyncSession, company_id: uuid.UUID, ids: set) -> Dict[uuid.UUID, str]:
    """Node id to name, for the ids that are agents of this company."""
    if not ids:
        return {}
    stmt = select(AgentOrgNode.id, AgentOrgNode.name).where(
        AgentOrgNode.id.in_(ids), AgentOrgNode.company_id == company_id
    )
    return {node_id: name for node_id, name in (await session.execute(stmt)).all()}


async def assignee_names(session: AsyncSession, company_id: Any, items: Sequence[Any]) -> Dict[Any, str]:
    """``item.id`` to the assignee's name, for the items whose assignee can be named in *company_id*."""
    refs = {item.id: ref for item in items if (ref := assignee_ref(item))}
    if not refs:
        return {}
    company = as_uuid(company_id)
    if company is None:  # no company to scope by, so nobody is named
        return {}
    person_ids = [ref for kind, ref in set(refs.values()) if kind == _PERSON]
    people, _may_act = await member_people(session, person_ids, company_id=company)
    agents = await _agent_names(session, company, {ref for kind, ref in refs.values() if kind == _AGENT})
    by_kind = {_PERSON: people, _AGENT: agents}
    return {item_id: by_kind[kind][ref] for item_id, (kind, ref) in refs.items() if ref in by_kind[kind]}
