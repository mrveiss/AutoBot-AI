# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one live read of a user's platform-admin flag (#23133, #13729)."""

import uuid
from typing import Any

from sqlalchemy import select

from user_management.models import User


async def is_platform_admin(session: Any, user_id: Any) -> bool:
    """The user's *current* ``users.is_platform_admin``, read from the database, never from a token claim.

    A malformed id or a user that does not exist is no admin.
    """
    try:
        parsed = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        return False
    result = await session.execute(select(User.is_platform_admin).where(User.id == parsed))
    return bool(result.scalar_one_or_none())
