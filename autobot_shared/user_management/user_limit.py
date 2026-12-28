# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An organization's user limit, and the one check that keeps to it (#24104).

Active users count: a deactivated or deleted one leaves a free place, so activating a user needs one
just as creating a user does. Lowering the limit below the present number removes nobody.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Integer, Uuid, column, func, select, table
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.user_management.user_service_errors import UserLimitError

#: ``max_users`` of an organization without a limit.
NO_USER_LIMIT = -1

# Each backend maps this table with a class of its own; the two columns read here are the same in both.
_ORGANIZATIONS = table("organizations", column("id", Uuid), column("max_users", Integer))


async def count_active_users(session: AsyncSession, user_model: Any, org_id: uuid.UUID) -> int:
    """How many users take a place in the organization."""
    query = select(func.count()).select_from(user_model).filter_by(org_id=org_id, is_active=True, deleted_at=None)
    return (await session.execute(query)).scalar() or 0


async def _lock_and_read_limit(session: AsyncSession, org_id: uuid.UUID) -> int | None:
    """The organization's limit; its row stays locked until the commit.

    A second request waits here, and then counts the user that the first one added. The lock (``FOR NO KEY
    UPDATE``) does not hold up rows that only refer to the organization.
    """
    query = select(_ORGANIZATIONS.c.max_users).where(_ORGANIZATIONS.c.id == org_id).with_for_update(key_share=True)
    return (await session.execute(query)).scalar_one_or_none()


async def refuse_beyond_user_limit(session: AsyncSession, user_model: Any, org_id: uuid.UUID | None) -> None:
    """Raise ``UserLimitError`` unless the organization has a free place; call it before the user is written."""
    if org_id is None:
        return
    limit = await _lock_and_read_limit(session, org_id)
    if limit is None or limit == NO_USER_LIMIT:  # None: no such organization, which the foreign key refuses
        return
    if await count_active_users(session, user_model, org_id) >= limit:
        raise UserLimitError(limit)
