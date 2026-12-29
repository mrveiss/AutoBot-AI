# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What deleting an organization means for its company, for both ways of doing it (#24103).

An organization of the user management and a company are one row. The user management deletes it through its
``organization.deletion`` connection point, which this module fills; the company's own route deletes it through
``CompanyService.delete``.
"""

import uuid
from functools import partial
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.after_commit import defer_until_commit
from autobot_shared.user_management.organization_service import OrganizationNotFoundError

from ..kb.collections import KbCollectionManager
from .company import CompanyNotFoundError, CompanyService


async def drop_company_collections(company_id: uuid.UUID) -> None:
    """Drop the knowledge collections a company's writes can make, once its deletion is committed (#13920).

    They come from the constants the writers use, so a collection cannot be created and then never cleaned up.
    ``drop_collection`` logs a failure and does not raise.
    """
    manager = KbCollectionManager()
    for suffix in (None, KbCollectionManager.AGENTS_SUFFIX, KbCollectionManager.DECISIONS_SUFFIX):
        await manager.drop_collection(KbCollectionManager.COMPANY_PREFIX, company_id, suffix)


async def before_organization_deletion(
    session: AsyncSession, org_id: uuid.UUID, actor_user_id: Optional[str] = None
) -> None:
    """Refuse it while there are child companies, else stop the agents, remove the contacts and queue the rest."""
    try:
        await CompanyService(session).prepare_deletion(org_id, actor_user_id)
    except CompanyNotFoundError as exc:  # another request deleted it while this one waited for its row
        raise OrganizationNotFoundError(f"Organization {org_id} not found") from exc
    defer_until_commit(session, partial(drop_company_collections, org_id), "drop the company's knowledge collections")
