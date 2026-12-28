# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""KB write guard — sub-company agents must not write to parent-company KB (GH#8598).

Prevents a sub-company agent from tagging KB facts with an ancestor org's
``organization_id``, which would silently inject content into the parent KB.
"""

import uuid
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from user_management.models.organization import Organization

logger = get_logger(__name__)

# "May write KB content across an organisation boundary" (#12786).
#
# This is a DIFFERENT question from ``is_admin_role`` and the member sets differ
# on purpose — compare them rather than the names:
#
#     ADMIN_ROLES         : admin, superadmin
#     CROSS_ORG_KB_ROLES  : platform_admin, superadmin
#
# ``admin`` is administrative *within its own organisation* and is deliberately
# absent here: the whole point of the guard below is that an org admin must not
# reach a parent org's KB namespace. Folding this into ``ADMIN_ROLES`` would add
# ``admin`` and delete the property the guard exists to enforce, so it stays a
# separate, named set.
#
# ``platform_admin``: no code path anywhere mints this role string — the
# platform-level flag the rest of the codebase uses is the boolean
# ``users.is_platform_admin`` / ``TenantContext.is_platform_admin``, not a role
# named ``platform_admin``. It is preserved rather than dropped (removing it
# would silently change this guard's behaviour if any deployment does set it),
# and reconciling the two spellings is tracked separately — see the PR for
# #12786.
CROSS_ORG_KB_ROLES: frozenset[str] = frozenset({"platform_admin", "superadmin"})


def _refusal(detail: str) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


async def _parent_company(session: AsyncSession, company_id: uuid.UUID) -> Optional[uuid.UUID]:
    """The parent of *company_id*, ``None`` for the top of the chain; HTTP 403 if there is no such living company.

    A missing or deleted company hides what is above it, so the walk cannot go on and must not count as "no parent"
    (#24059).
    """
    result = await session.execute(
        select(Organization.parent_org_id, Organization.deleted_at).where(Organization.id == company_id)
    )
    row = result.one_or_none()
    if row is None or row.deleted_at is not None:
        logger.warning("KB write guard blocked: company %s does not exist or is deleted", company_id)
        raise _refusal("A company named in this write could not be verified")
    return row.parent_org_id


async def assert_not_writing_to_ancestor_kb(
    requester_org_id: Optional[str],
    target_org_id: Optional[str],
    session: AsyncSession,
) -> None:
    """Raise HTTP 403 if *target_org_id* is an ancestor of *requester_org_id*, or if that cannot be told.

    Sub-company agents may write to their own org's KB or to child orgs, but
    must not be able to write into a parent (ancestor) org's KB namespace.

    Skips the check when either ID is absent or they are the same org. An id that is no UUID, a requester that does not
    exist, a deleted company in the chain and a target that is no living company are refused (#24059): a lookup that
    fails never means "allowed".
    """
    if not requester_org_id or not target_org_id:
        return
    if requester_org_id == target_org_id:
        return

    try:
        requester_uuid = uuid.UUID(requester_org_id)
        target_uuid = uuid.UUID(target_org_id)
    except (ValueError, AttributeError):
        logger.warning("KB write guard blocked: a company id is not a UUID")
        raise _refusal("The company id of this write is not valid") from None
    if requester_uuid == target_uuid:
        return

    await _parent_company(session, target_uuid)  # the target must be a living company as well
    visited: set[uuid.UUID] = {requester_uuid}
    current_id: uuid.UUID = requester_uuid
    while (parent_id := await _parent_company(session, current_id)) is not None:
        if parent_id == target_uuid:
            logger.warning(
                "KB write guard blocked: sub-company %s attempted write to ancestor KB %s",
                requester_org_id,
                target_org_id,
            )
            raise _refusal("Sub-company agents may not write to a parent company's knowledge base")
        if parent_id in visited:
            return  # a cycle: every company above the requester has been compared
        visited.add(parent_id)
        current_id = parent_id
