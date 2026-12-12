# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one activity row a Company OS mutator writes (#20101).

Every mutator that names its acting user (``actor``/``actor_user_id``) records the change through
here, in the caller's transaction: the row is written before the caller commits, so a failed audit
write (``ActivityRecordError``) fails the operation and rolls the change back. No acting user is the
system's act, the same as every other service's ``_audit``.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional, Union

from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.enums import ActivityEventType
from llc.services.actor import audit, resolve_actor


async def audit_company_os(
    log: Any,
    session: AsyncSession,
    company_id: uuid.UUID,
    event: ActivityEventType,
    entity: tuple[str, uuid.UUID],
    actor: Union[uuid.UUID, str, None],
    *,
    after: Optional[dict[str, Any]] = None,
    before: Optional[dict[str, Any]] = None,
) -> None:
    """Write one row for *event* on ``entity = (entity_type, row id)`` by *actor* (``None`` is the system)."""
    who = resolve_actor(user_id=str(actor) if actor else None)
    await audit(
        log,
        session,
        company_id=str(company_id),
        actor_type=who.type,
        actor_id=who.id,
        event_type=event,
        entity_type=entity[0],
        entity_id=str(entity[1]),
        before=before,
        after=after,
        metadata=who.metadata(),
    )
