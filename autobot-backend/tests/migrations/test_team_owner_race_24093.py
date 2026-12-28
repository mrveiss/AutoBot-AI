# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two requests that each take one of a team's two owners away: the second is refused (#24093).

Session A makes its change and keeps its transaction open; session B makes the other one. B must be seen
waiting on A (``pg_blocking_pids``) before A commits, so the overlap is forced and not hoped for. SQLite has
no row locks, so this needs the real Postgres of the migration gate (``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from autobot_shared.db_session import async_session_scope
from autobot_shared.user_management.base_service import TenantContext
from autobot_shared.user_management.team_service import MembershipError, TeamService
from tests.migrations.conftest import create_all_schema, requires_postgres
from tests.migrations.test_membership_lock_19985 import _DEADLINE_SECONDS, _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture(autouse=True)
def _membership_epoch_store(monkeypatch):
    """A removal bumps the team-membership epoch in Redis after the commit; that store is not under test."""
    from autobot_shared import membership_epoch  # noqa: PLC0415

    monkeypatch.setattr(membership_epoch, "bump_membership_epoch", AsyncMock(return_value="e"))


@pytest.fixture
async def maker(fresh_db_url):
    await create_all_schema(fresh_db_url)
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _team(maker, **roles: str) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:  # noqa: ANN001
    """One team with one user per name in *roles*; return its id and the ids of the users."""
    from user_management.models import Organization, Team, TeamMembership, User

    org, team, ids = uuid.uuid4(), uuid.uuid4(), {name: uuid.uuid4() for name in roles}
    async with maker() as session, session.begin():
        session.add(Organization(id=org, name="Example", slug="example", settings={}))
        await session.flush()
        session.add(Team(id=team, org_id=org, name="Docs", settings={}))
        session.add_all([User(id=ids[n], org_id=org, email=f"{n}@example.test", username=n) for n in roles])
        await session.flush()
        session.add_all([TeamMembership(team_id=team, user_id=ids[n], role=role) for n, role in roles.items()])
    return team, ids


async def _remove(session, team: uuid.UUID, user: uuid.UUID) -> None:  # noqa: ANN001
    await TeamService(session, TenantContext()).remove_member(team, user)


async def _demote(session, team: uuid.UUID, user: uuid.UUID) -> None:  # noqa: ANN001
    await TeamService(session, TenantContext()).change_member_role(team, user, "member")


async def _promote(session, team: uuid.UUID, user: uuid.UUID) -> None:  # noqa: ANN001
    await TeamService(session, TenantContext()).change_member_role(team, user, "owner")


async def _attempt(maker, change, team: uuid.UUID, user: uuid.UUID) -> str:  # noqa: ANN001
    """One change in its own transaction, by a caller whose session has read the team before; how it ended."""
    try:
        async with async_session_scope(maker) as session:
            read_before = await TeamService(session, TenantContext()).get_team(team)
            await change(session, team, user)
            assert read_before is not None  # also keeps the roles it read in the session until here
    except MembershipError as exc:
        return str(exc)
    return "changed"


async def _race(maker, held: tuple, racing: tuple, team: uuid.UUID, *, blocks: bool = True) -> str:  # noqa: ANN001
    """Make the change *held* and commit it only once *racing* waits for it (or, without *blocks*, has ended)."""
    async with async_session_scope(maker) as first:
        await held[0](first, team, held[1])
        pid = await _backend_pid(first)
        late = asyncio.create_task(_attempt(maker, racing[0], team, racing[1]))
        try:
            if blocks:
                await _wait_until_blocked_on(maker, pid, late)
            else:
                await asyncio.wait_for(asyncio.shield(late), _DEADLINE_SECONDS)
            await first.commit()
            return await late
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)


async def _owners(maker, team: uuid.UUID) -> list[uuid.UUID]:  # noqa: ANN001
    from user_management.models import TeamMembership

    async with maker() as session:
        query = select(TeamMembership.user_id).where(TeamMembership.team_id == team, TeamMembership.role == "owner")
        return list((await session.execute(query)).scalars())


@pytest.mark.parametrize("held", [_remove, _demote])
@pytest.mark.parametrize(
    ("racing", "refusal"),
    [(_remove, "Cannot remove the last owner."), (_demote, "Cannot demote the last owner.")],
)
async def test_the_second_of_two_waits_and_is_refused_like_a_single_request(
    maker, held, racing, refusal
):  # noqa: ANN001
    team, user = await _team(maker, ada="owner", bob="owner")

    outcome = await _race(maker, (held, user["ada"]), (racing, user["bob"]), team)

    assert outcome.startswith(refusal)
    assert await _owners(maker, team) == [user["bob"]]


async def test_a_member_made_owner_meanwhile_is_not_removed_as_a_member(maker):  # noqa: ANN001
    """The removal has read "member" before it waits; it has to go by the role that is stored after the wait."""
    team, user = await _team(maker, ada="owner", bob="member")

    async def hand_over(session, team_id, new_owner):  # noqa: ANN001
        await _promote(session, team_id, new_owner)
        await _demote(session, team_id, user["ada"])

    outcome = await _race(maker, (hand_over, user["bob"]), (_remove, user["bob"]), team)

    assert outcome.startswith("Cannot remove the last owner.")
    assert await _owners(maker, team) == [user["bob"]]


async def test_control_without_the_lock_no_owner_is_left(maker, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(TeamService, "_lock_members", AsyncMock())
    team, user = await _team(maker, ada="owner", bob="owner")

    outcome = await _race(maker, (_remove, user["ada"]), (_remove, user["bob"]), team, blocks=False)

    assert (outcome, await _owners(maker, team)) == ("changed", [])
