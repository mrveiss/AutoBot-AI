# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the members list tells a client besides the members (#20073, #13956).

``user_management.people`` describes the people; :func:`viewer_standing` describes the caller.
The standing is computed here from the verified tenant context, never from request data,
so a client can only reflect it. The server still refuses a change the caller may not make.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from .authz import NotAuthorisedError, membership_role, require_company_admin_unless_platform
from .membership_policy import grantable_roles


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
