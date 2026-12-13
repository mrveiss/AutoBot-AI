# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The principal an admin-recorded usage event is billed to (#23064).

``POST /usage/record`` lets an admin record an event for another user. The user's counters go to that user, and the
organisation totals go to THAT user's organisation, never the admin's own.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from autobot_shared.logging_manager import get_logger
from user_management.database import get_async_session_factory
from user_management.models import User

logger = get_logger(__name__)


def _named(user_id: str):
    """The row filter for a user an admin named: by id when it is one, else by username."""
    try:
        return User.id == uuid.UUID(user_id)
    except ValueError:
        return User.username == user_id


async def named_user_principal(user_id: str) -> tuple[str, str]:
    """``(principal id, organisation id)`` of the user an admin named.

    The principal id is the one chat spend and the budget gate key a user by. A user that is not found, has no
    organisation or cannot be read gives ``(user_id, "")``: the event is counted for the name as given and for no
    organisation, never for the admin's.
    """
    try:
        async with get_async_session_factory()() as session:
            row = (await session.execute(select(User.id, User.org_id).where(_named(user_id)))).first()
    except Exception as exc:  # noqa: BLE001 -- an unreadable user table must not lose the usage record
        logger.warning("usage: the named user's organisation could not be read: %s", type(exc).__name__)
        return user_id, ""
    if row is None:
        return user_id, ""
    return str(row.id), str(row.org_id) if row.org_id else ""
