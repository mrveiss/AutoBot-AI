# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""KB write guard — a company's agents write to its own KB or to one below it (GH#8598).

Prevents an agent from tagging KB facts with the ``organization_id`` of a parent or of an
unrelated company, which would silently inject content into that company's KB.
"""

import uuid
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from llc.services.tree_walk import walk_up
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


def _parent_of(row: Optional[Row], company_id: uuid.UUID) -> Optional[uuid.UUID]:
    """The parent in *row*, ``None`` for the top of the chain; HTTP 403 if there is no such living company.

    A missing or deleted company hides what is above it, so the walk cannot go on and must not count as "no parent"
    (#24059).
    """
    if row is None or row.deleted_at is not None:
        logger.warning("KB write guard blocked: company %s does not exist or is deleted", company_id)
        raise _refusal("A company named in this write could not be verified")
    return row.parent_org_id


async def _parent_company(session: AsyncSession, company_id: uuid.UUID) -> Optional[uuid.UUID]:
    """The parent of one company, refused as :func:`_parent_of` refuses."""
    result = await session.execute(
        select(Organization.parent_org_id, Organization.deleted_at).where(Organization.id == company_id)
    )
    return _parent_of(result.one_or_none(), company_id)


async def _is_below(session: AsyncSession, company: uuid.UUID, other: uuid.UUID) -> bool:
    """Whether *other* is below *company*; HTTP 403 when a company from *other* to the top cannot be read.

    Companies that are each other's parents get a no: nothing says which of them is above.
    The chain is read in one statement and then judged from *other* upwards.
    """
    above = walk_up(Organization.id, Organization.parent_org_id, other)
    stored = select(Organization.id, Organization.parent_org_id, Organization.deleted_at)
    result = await session.execute(stored.where(Organization.id.in_(select(above.c.id))))
    rows = {row.id: row for row in result}
    chain: list[uuid.UUID] = []
    current: Optional[uuid.UUID] = other
    while current is not None:
        if current in chain:
            return False
        chain.append(current)
        current = _parent_of(rows.get(current), current)
    return company in chain[1:]


async def assert_not_writing_to_ancestor_kb(
    requester_org_id: Optional[str],
    target_org_id: Optional[str],
    session: AsyncSession,
) -> None:
    """Raise HTTP 403 unless *target_org_id* is the requester's own company or one below it.

    Sub-company agents may write to their own org's KB or to child orgs. A parent's is refused, and so is that of a
    company beside theirs or of an unrelated one.

    Skips the check when either ID is absent or they are the same org. An ID that is no UUID, a requester that does not
    exist, a deleted company in the chain and a target that is no living company are refused (#24059): a lookup that
    fails never means "allowed".
    """
    requester_uuid, target_uuid = _company_uuid(requester_org_id), _company_uuid(target_org_id)
    if requester_uuid is None or target_uuid is None or requester_uuid == target_uuid:
        return

    await _parent_company(session, requester_uuid)  # the requester must be a living company as well
    if not await _is_below(session, requester_uuid, target_uuid):
        logger.warning("KB write guard blocked: company %s, write to the KB of %s", requester_uuid, target_uuid)
        raise _refusal("A company may write only to its own knowledge base or to that of a company below it")


async def is_company_below(company_id: str, other_id: str) -> bool:
    """Whether *other_id* is a living company below *company_id*: the module's rule for the Knowledge base (#24050).

    An id, a company or a database that cannot be read is a no.
    """
    try:
        company, other = _company_uuid(company_id), _company_uuid(other_id)
        if company is None or other is None:
            return False
        async with get_async_session_factory()() as session:
            return await _is_below(session, company, other)
    except HTTPException:
        return False
    except Exception as error:  # noqa: BLE001 -- whatever stops the lookup, the answer must not be "allowed"
        logger.error("KB write guard: the companies could not be read (%s)", type(error).__name__)
        return False
