# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An organization can be deleted for good, and its audit row still says which one it was (#24103).

SQLite does not check foreign keys here, so only PostgreSQL shows that no row left behind names the deleted one.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management import organization_service as shared_service
from autobot_shared.user_management.base_service import TenantContext
from tests.migrations.conftest import create_all_schema, requires_postgres

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


async def test_a_permanent_delete_by_a_member_commits_and_leaves_its_audit_row(
    fresh_db_url, monkeypatch
):  # noqa: ANN001
    from autobot_shared import membership_epoch  # noqa: PLC0415
    from autobot_shared.user_management.models.audit import AuditLog  # noqa: PLC0415
    from user_management.models import Organization, User  # noqa: PLC0415
    from user_management.services.organization_service import OrganizationService  # noqa: PLC0415

    # Redis and what an installed package adds are not under test.
    monkeypatch.setattr(membership_epoch, "bump_membership_epoch", AsyncMock(return_value="e"))
    monkeypatch.setattr(shared_service, "queue_member_token_revocation", AsyncMock(return_value={}))
    monkeypatch.setattr(OrganizationService, "before_deletion", AsyncMock())
    await create_all_schema(fresh_db_url)
    engine = create_async_engine(fresh_db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    org, ada = uuid.uuid4(), uuid.uuid4()
    async with maker() as session, session.begin():
        session.add(Organization(id=org, name="Example", slug="example", settings={}))
        await session.flush()
        session.add(User(id=ada, org_id=org, email="ada@example.test", username="ada"))

    async with async_session_scope(maker) as session:
        service = OrganizationService(session, TenantContext(user_id=ada, is_platform_admin=True))
        await service.delete_organization(org, hard_delete=True)

    async with maker() as session:
        left = [await session.scalar(select(func.count()).select_from(model)) for model in (Organization, User)]
        row = (await session.execute(select(AuditLog).where(AuditLog.resource_id == org))).scalar_one()
    await engine.dispose()
    assert left == [0, 0]
    assert (row.org_id, row.org_ref, row.details["hard_delete"]) == (None, str(org), True)
    assert (row.user_id, row.actor) == (None, str(ada)), "the administrator was a member and went with it"
