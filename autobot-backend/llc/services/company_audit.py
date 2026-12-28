# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ``company.created`` activity row (#20101)."""

from typing import Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from llc.models.enums import ActivityEventType
from user_management.models.organization import Organization

from .actor import audit, resolve_actor


async def audit_company_created(
    log: Any, session: AsyncSession, org: Organization, actor_user_id: Optional[str]
) -> None:
    """Write the row in the create's transaction; a failed write fails the create (``ActivityRecordError``).

    No ``actor_user_id`` is the system's act.
    """
    who = resolve_actor(user_id=actor_user_id)
    parent = org.parent_org_id
    await audit(
        log,
        session,
        company_id=str(org.id),
        actor_type=who.type,
        actor_id=who.id,
        event_type=ActivityEventType.COMPANY_CREATED,
        entity_type="company",
        entity_id=str(org.id),
        after={"name": org.name, "slug": org.slug, "parent_org_id": parent and str(parent)},
        metadata=who.metadata(),
    )
