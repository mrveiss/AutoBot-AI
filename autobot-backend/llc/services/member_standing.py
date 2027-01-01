# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the members list tells a client besides the members (#20073, #13956).

``person_is_active`` and :func:`member_people` describe the people; :func:`viewer_standing` describes
the caller. The standing is computed here from the verified tenant context, never from request data,
so a client can only reflect it. The server still refuses a change the caller may not make.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, Dict, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.user_management.login_eligibility import login_refusal
from user_management.models.user import User

from ..models.membership import LLCCompanyMembership
from .authz import NotAuthorisedError, membership_role, require_company_admin_unless_platform
from .membership_policy import grantable_roles


def person_is_active(is_active: Optional[bool], deleted_at: Optional[Any]) -> bool:
    """Whether a person may still be given work (#13956).

    Both the members picker and the org chart ask this, and they must not diverge -- so neither
    computes it inline. Deliberately *not* a filter: the org chart is where a company reads its own
    structure, and dropping someone who has left rewrites that structure silently. The answer is
    rendered, not applied: the surfaces show the person and mark them, and the picker refuses them
    as an assignee.

    A user row that is missing entirely (outer join miss) is inactive: nothing is known about them,
    and "unknown" must never read as "available".
    """
    # `None` for `is_active` reaches here from an outer-join miss, not from a real column value: refused.
    return login_refusal(SimpleNamespace(is_active=is_active, deleted_at=deleted_at)) is None


async def member_people(
    session: AsyncSession, user_ids: Sequence[uuid.UUID], *, company_id: Optional[uuid.UUID] = None
) -> Tuple[Dict[uuid.UUID, str], Dict[uuid.UUID, bool]]:
    """``(display names, may be given work)`` by user id, for the users that still have a row.

    ``User.full_name`` is a hybrid property, so the canonical "display_name, else username" rule
    is selected in SQL (#13957); a returned row always has the NOT NULL ``username`` to fall back to.
    With *company_id*, only users who are members of that company are returned (#15431).
    """
    if not user_ids:
        return {}, {}
    stmt = select(User.id, User.full_name, User.is_active, User.deleted_at).where(User.id.in_(user_ids))
    if company_id is not None:
        stmt = stmt.join(LLCCompanyMembership, LLCCompanyMembership.user_id == User.id).where(
            LLCCompanyMembership.company_id == company_id
        )
    rows = (await session.execute(stmt)).all()
    return (
        {uid: name for uid, name, _ia, _da in rows},
        {uid: person_is_active(ia, da) for uid, _name, ia, da in rows},
    )


async def display_name_of(session: AsyncSession, user_id: uuid.UUID) -> Optional[str]:
    """The display name of one user (``display_name``, else ``username``), or ``None`` for no such user (#21136).

    The single-user form of :func:`member_people`, so a route that names one actor does not copy the lookup.
    """
    names, _active = await member_people(session, [user_id])
    return names.get(user_id)


async def viewer_standing(
    session: AsyncSession, company_id: uuid.UUID, viewer_id: Optional[uuid.UUID], *, platform_admin: bool
) -> Dict[str, Any]:
    """The caller's own role here and the roles they may grant or revoke.

    ``viewer_role`` is ``None`` for a caller with no membership (a platform admin in a company it
    does not belong to). ``viewer_grantable_roles`` is what :mod:`membership_policy` would allow.
    ``viewer_can_manage`` is whether the company owner/admin writes would let the caller through (#20542):
    the very check the CEO routes make, :func:`require_company_admin_unless_platform`, so a platform admin
    with no membership is told ``True`` and the client keeps no copy of the rule.
    """
    role = None if viewer_id is None else await membership_role(session, company_id, viewer_id, for_update=False)
    return {
        "viewer_role": role,
        "viewer_can_manage": await _may_manage(session, company_id, viewer_id, platform_admin),
        "viewer_grantable_roles": grantable_roles(role, platform_admin=platform_admin),
    }


async def _may_manage(
    session: AsyncSession, company_id: uuid.UUID, viewer_id: Optional[uuid.UUID], platform_admin: bool
) -> bool:
    """Whether the owner/admin gate the company writes share lets this caller through."""
    try:
        await require_company_admin_unless_platform(session, company_id, viewer_id, platform_admin=platform_admin)
    except NotAuthorisedError:
        return False
    return True
