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
from user_management.database import get_async_session_factory
from user_management.models.organization import Organization

logger = get_logger(__name__)


def _refusal(detail: str) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def _company_uuid(named: Optional[str]) -> Optional[uuid.UUID]:
    """The company id *named* as a UUID, ``None`` when no company is named; HTTP 403 for one that cannot be read."""
    if not named:
        return None
    try:
        return uuid.UUID(named)
    except (ValueError, AttributeError):
        logger.warning("KB write guard blocked: a company id is not a UUID")
        raise _refusal("The company id of this write is not valid") from None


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

    Skips the check when either ID is absent or they are the same org. An ID that is no UUID, a requester that does not
    exist, a deleted company in the chain and a target that is no living company are refused (#24059): a lookup that
    fails never means "allowed".
    """
    requester_uuid, target_uuid = _company_uuid(requester_org_id), _company_uuid(target_org_id)
    if requester_uuid is None or target_uuid is None or requester_uuid == target_uuid:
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


async def is_company_below(company_id: str, other_id: str) -> bool:
    """Whether *other_id* is a living company below *company_id*: the module's rule for the Knowledge base (#24050).

    Walks up from *other_id*. An id or a company that cannot be read is a no.
    """
    try:
        company, current = _company_uuid(company_id), _company_uuid(other_id)
        async with get_async_session_factory()() as session:
            seen: set[uuid.UUID] = set()
            while current is not None and current not in seen:
                seen.add(current)
                current = await _parent_company(session, current)
                if current is not None and current == company:
                    await _parent_company(session, company)  # the caller's own company must be a living one too
                    return True
    except HTTPException:
        return False
    return False
