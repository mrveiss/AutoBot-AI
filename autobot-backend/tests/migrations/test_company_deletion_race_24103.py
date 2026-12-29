# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is written into a company while it is being deleted goes with it or is refused, on two real sessions (#24103).

The first session keeps its transaction open. The second must be seen waiting for it (``pg_blocking_pids``) before
the first one commits. ``llc/tests/test_contacts_idor.py`` checks that the contact route takes this lock.

Real Postgres only (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.migrations.conftest import requires_postgres, run_alembic
from tests.migrations.test_membership_lock_19985 import _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture()
async def maker(fresh_db_url):
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _add_company(session, parent: uuid.UUID | None = None) -> uuid.UUID:  # noqa: ANN001
    from llc.models.company import CompanyCreate
    from llc.services.company import CompanyService

    slug = f"acme-{uuid.uuid4().hex[:8]}"
    return (await CompanyService(session).create(CompanyCreate(name=slug, slug=slug, parent_org_id=parent))).id


async def _add_contact(session, company: uuid.UUID) -> None:  # noqa: ANN001
    from llc.services.contact import ContactService
    from llc.services.delete_guard import keep_company

    await keep_company(session, company)
    await ContactService().create(session, company, "Ada Lovelace")


async def _delete_company(session, company: uuid.UUID) -> None:  # noqa: ANN001
    from llc.services.company import CompanyService

    await CompanyService(session).delete(company)


async def _committed(maker, write, company: uuid.UUID) -> None:  # noqa: ANN001
    async with maker() as session:
        await write(session, company)
        await session.commit()


async def _overlap(maker, company: uuid.UUID, first, second) -> None:  # noqa: ANN001
    """Commit *first* only once *second* waits for it, then let *second* finish; its refusal is raised."""
    async with maker() as holding:
        await first(holding, company)
        pid = await _backend_pid(holding)
        late = asyncio.create_task(_committed(maker, second, company))
        try:
            await _wait_until_blocked_on(maker, pid, late)
            await holding.commit()
            await late
        finally:
            if not late.done():
                late.cancel()
            await asyncio.gather(late, return_exceptions=True)


async def _counts(maker) -> tuple[int, int]:  # noqa: ANN001
    """How many companies are not deleted, and how many contacts there are."""
    from llc.models.contact import LLCContact
    from user_management.models.organization import Organization

    async with maker() as session:
        live = sa.select(sa.func.count()).select_from(Organization).where(Organization.deleted_at.is_(None))
        contacts = sa.select(sa.func.count()).select_from(LLCContact)
        return await session.scalar(live), await session.scalar(contacts)


async def test_a_company_that_is_being_deleted_takes_nothing_new(maker):  # noqa: ANN001
    from llc.services.company import CompanyNotFoundError

    async with maker() as session:
        for_child, for_contact = await _add_company(session), await _add_company(session)
        await session.commit()

    with pytest.raises(CompanyNotFoundError):
        await _overlap(maker, for_child, _delete_company, _add_company)
    with pytest.raises(HTTPException) as refused:
        await _overlap(maker, for_contact, _delete_company, _add_contact)

    assert refused.value.status_code == 404
    assert await _counts(maker) == (0, 0)


async def test_a_deletion_sees_what_was_being_added(maker):  # noqa: ANN001
    from llc.services.company import CompanyHasChildrenError

    async with maker() as session:
        with_child, with_contact = await _add_company(session), await _add_company(session)
        await session.commit()

    with pytest.raises(CompanyHasChildrenError):
        await _overlap(maker, with_child, _add_company, _delete_company)
    await _overlap(maker, with_contact, _add_contact, _delete_company)

    assert await _counts(maker) == (2, 0), "the parent and its child are there, the other one's contact is not"
