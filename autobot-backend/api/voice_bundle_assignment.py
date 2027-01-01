# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one read and the one write of a person's voice bundle assignment (#20976).

Both path pairs call these: ``/api/voice/users/{id}/bundle`` (voice_bundle_user) and
``/api/admin/voice/bundle/{id}`` (voice_bundle_admin). Who may call a path, and what it audits,
stays with its route.
"""

from typing import Callable, Optional

from fastapi import HTTPException

from api.voice_bundle_constants import VALID_BUNDLES
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

_SELECT = "SELECT bundle_name FROM user_voice_bundle WHERE user_id = :uid"
_DELETE = "DELETE FROM user_voice_bundle WHERE user_id = :uid"
_UPSERT = """
    INSERT INTO user_voice_bundle (user_id, bundle_name, assigned_by, assigned_at)
    VALUES (:uid, :bundle, :by, NOW())
    ON CONFLICT (user_id) DO UPDATE
      SET bundle_name = EXCLUDED.bundle_name,
          assigned_by = EXCLUDED.assigned_by,
          assigned_at = EXCLUDED.assigned_at
    """


async def _stored_bundle(session, user_id: str) -> Optional[str]:
    from sqlalchemy import text  # noqa: PLC0415

    row = await session.execute(text(_SELECT), {"uid": user_id})
    result = row.fetchone()
    return result[0] if result else None


async def read_assignment(user_id: str) -> Optional[str]:
    """The person's explicit assignment, or ``None``; a database failure is a 500."""
    try:
        from user_management.database import db_session_context  # noqa: PLC0415

        async with db_session_context() as session:
            return await _stored_bundle(session, user_id)
    except Exception as exc:
        logger.error("get_user_bundle: DB error: %s", exc)
        raise HTTPException(status_code=500, detail="Database error") from exc


async def _store(user_id: str, bundle_name: Optional[str], assigned_by: str) -> Optional[str]:
    from sqlalchemy import text  # noqa: PLC0415

    from user_management.database import db_session_context  # noqa: PLC0415

    async with db_session_context() as session:
        if bundle_name is None:
            await session.execute(text(_DELETE), {"uid": user_id})
        else:
            await session.execute(text(_UPSERT), {"uid": user_id, "bundle": bundle_name, "by": assigned_by})
        await session.commit()
        # Re-read after commit so the response reflects the actual stored value.
        return await _stored_bundle(session, user_id)


async def write_assignment(
    user_id: str,
    bundle_name: Optional[str],
    assigned_by: str,
    on_failure: Optional[Callable[[Exception], None]] = None,
) -> Optional[str]:
    """Assign, or for ``None`` clear, and return what is stored.

    An unknown name is a 422. A database failure calls *on_failure* (a route's failure audit) and is a 500.
    """
    if bundle_name is not None and bundle_name not in VALID_BUNDLES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid bundle_name '{bundle_name}'. Valid: {sorted(VALID_BUNDLES)}",
        )
    try:
        return await _store(user_id, bundle_name, assigned_by)
    except Exception as exc:
        if on_failure is not None:
            on_failure(exc)
        logger.error("set_user_bundle: DB error: %s", exc)
        raise HTTPException(status_code=500, detail="Database error") from exc
