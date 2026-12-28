# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two requests that each want an organization's last free place: the second is refused (#24104).

Session A adds its user and keeps its transaction open; session B adds the other one. B must be seen waiting
on A before A commits, so the overlap is forced and not hoped for. SQLite has no row locks, so this needs the
real Postgres of the migration gate (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management.user_limit import count_active_users
from autobot_shared.user_management.user_service_errors import UserLimitError
from tests.migrations.conftest import create_all_schema, requires_postgres
from tests.migrations.test_membership_lock_19985 import _DEADLINE_SECONDS, _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture(autouse=True)
def _membership_epoch_store(monkeypatch):
    """An activation bumps the team-membership epoch in Redis after the commit; that store is not under test."""
    from autobot_shared import membership_epoch  # noqa: PLC0415

    monkeypatch.setattr(membership_epoch, "bump_membership_epoch", AsyncMock(return_value="e"))


@pytest.fixture
async def maker(fresh_db_url):
    await create_all_schema(fresh_db_url)
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _organization(maker) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: ANN001
    """An organization with two places, one of them taken, and a deactivated user; the ids of both."""
    from user_management.models import Organization, User

    org, away = uuid.uuid4(), uuid.uuid4()
    async with maker() as session, session.begin():
        session.add(Organization(id=org, name="Example", slug="example", settings={}, max_users=2))
        await session.flush()
        session.add(User(id=uuid.uuid4(), org_id=org, email="ada@example.test", username="ada"))
        session.add(User(id=away, org_id=org, email="away@example.test", username="away", is_active=False))
    return org, away


async def _add(session, name: str, org: uuid.UUID, away: uuid.UUID) -> None:  # noqa: ANN001
    """Make the user *name*, or bring back the deactivated one."""
    from user_management.services.user_service import UserService

    service = UserService(session)
    if name == "away":
        await service.activate_user(away)
    else:
        await service.create_user(email=f"{name}@example.test", username=name, org_id=org)


async def _attempt(maker, name: str, org: uuid.UUID, away: uuid.UUID) -> str:  # noqa: ANN001
    try:
        async with async_session_scope(maker) as session:
            await _add(session, name, org, away)
    except UserLimitError:
        return "refused"
    return "added"


async def _race(maker, held: str, racing: str, *, blocks: bool = True) -> tuple[str, int]:  # noqa: ANN001
    """Add *held*, and commit it only once *racing* waits for it (or, without *blocks*, has ended)."""
    from user_management.models import User

    org, away = await _organization(maker)
    async with async_session_scope(maker) as first:
        await _add(first, held, org, away)
        pid = await _backend_pid(first)
        late = asyncio.create_task(_attempt(maker, racing, org, away))
        try:
            if blocks:
                await _wait_until_blocked_on(maker, pid, late)
            else:
                await asyncio.wait_for(asyncio.shield(late), _DEADLINE_SECONDS)
            await first.commit()
            outcome = await late
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)
    async with maker() as session:
        return outcome, await count_active_users(session, User, org)


@pytest.mark.parametrize(("held", "racing"), [("bob", "cid"), ("bob", "away"), ("away", "bob")])
async def test_the_second_one_waits_and_is_refused(maker, held, racing):  # noqa: ANN001
    assert await _race(maker, held, racing) == ("refused", 2)


async def test_two_activations_of_one_account_take_one_place(maker):  # noqa: ANN001
    assert await _race(maker, "away", "away") == ("added", 2)
