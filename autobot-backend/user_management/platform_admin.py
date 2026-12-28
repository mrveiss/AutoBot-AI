# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one live read of a user's platform-admin flag (#23133, #13729), the gate #16333's ratchet records."""

import uuid
from typing import Any, Optional

from sqlalchemy import select

from autobot_shared.logging_manager import get_logger
from user_management.database import get_async_session_factory
from user_management.models import User

logger = get_logger(__name__)


async def _read_flag(session: Any, user_id: uuid.UUID) -> bool:
    result = await session.execute(select(User.is_platform_admin).where(User.id == user_id))
    return bool(result.scalar_one_or_none())


async def is_platform_admin(session: Optional[Any], user_id: Any) -> bool:
    """The user's *current* ``users.is_platform_admin``, read from the database, never from a token claim.

    A malformed id or a user that does not exist is no admin. With no ``session`` it opens its own and fails
    closed: a status that cannot be read is no admin, never trusted.
    """
    try:
        parsed = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        return False
    if session is not None:
        return await _read_flag(session, parsed)
    try:
        async with get_async_session_factory()() as own:
            return await _read_flag(own, parsed)
    except Exception as exc:  # fail closed: an unreadable user is refused, never trusted
        logger.warning("Platform admin status could not be read: %s", exc.__class__.__name__)
        return False
