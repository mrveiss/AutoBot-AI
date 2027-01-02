# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Activating an organization against a real database: its teams, and a deactivation at the same time (#24094).

In the race, session A switches and keeps its transaction open; session B switches the other way and must be
seen waiting on A before A commits. B then decides on what A stored, so the organization ends as B says. SQLite
has no row locks, so this needs the real Postgres of the migration gate (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management import password_epoch
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.team_service import TeamService
from tests.migrations.conftest import create_all_schema, requires_postgres
from tests.migrations.test_membership_lock_19985 import _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture(autouse=True)
def _revocation_stores(monkeypatch):
    """The two stores written after a commit; neither is under test."""
    from autobot_shared import membership_epoch  # noqa: PLC0415

    monkeypatch.setattr(membership_epoch, "bump_membership_epoch", AsyncMock(return_value="e"))
    password_epoch.use_epoch_store(get_epoch=AsyncMock(return_value=None), set_epoch=AsyncMock(return_value=1))
    yield
    password_epoch.reset_epoch_store()


@pytest.fixture
async def maker(fresh_db_url):
    await create_all_schema(fresh_db_url)
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _organization(maker, *, active: bool) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: ANN001
    """An organization with one team and one member of it; the ids of the organization and the member."""
    from user_management.models import Organization, Team, TeamMembership, User

    org, team, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with maker() as session, session.begin():
        session.add(Organization(id=org, name="Example", slug="example", settings={}, is_active=active))
        await session.flush()
        session.add(Team(id=team, org_id=org, name="Docs", settings={}))
        session.add(User(id=user, org_id=org, email="ada@example.test", username="ada"))
        await session.flush()
        session.add(TeamMembership(team_id=team, user_id=user, role="owner"))
    return org, user


async def _switch(session, switch: str, org: uuid.UUID) -> None:  # noqa: ANN001
    from user_management.services.organization_service import OrganizationService

    service = OrganizationService(session, TenantContext(is_platform_admin=True))
    await getattr(service, f"{switch}_organization")(org)


async def _commit_switch(maker, switch: str, org: uuid.UUID) -> None:  # noqa: ANN001
    async with async_session_scope(maker) as session:
        await _switch(session, switch, org)


async def _is_active(maker, org: uuid.UUID) -> bool:  # noqa: ANN001
    from user_management.models import Organization

    async with maker() as session:
        return (await session.execute(select(Organization.is_active).where(Organization.id == org))).scalar_one()


async def _team_names(maker, user: uuid.UUID) -> list[str]:  # noqa: ANN001
    async with maker() as session:
        return [team.name for team in await TeamService(session, TenantContext()).get_user_teams(user)]


async def test_its_teams_give_access_again(maker):  # noqa: ANN001
    org, user = await _organization(maker, active=True)

    await _commit_switch(maker, "deactivate", org)
    assert await _team_names(maker, user) == []

    await _commit_switch(maker, "activate", org)
    assert await _team_names(maker, user) == ["Docs"]


@pytest.mark.parametrize(
    ("active", "held", "racing", "ends_active"),
    [(True, "deactivate", "activate", True), (False, "activate", "deactivate", False)],
)
async def test_the_second_switch_waits_and_has_the_last_word(maker, active, held, racing, ends_active):  # noqa: ANN001
    org, _user = await _organization(maker, active=active)
    async with async_session_scope(maker) as first:
        await _switch(first, held, org)
        pid = await _backend_pid(first)
        late = asyncio.create_task(_commit_switch(maker, racing, org))
        try:
            await _wait_until_blocked_on(maker, pid, late)
            await first.commit()
            await late
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)

    assert await _is_active(maker, org) is ends_active
