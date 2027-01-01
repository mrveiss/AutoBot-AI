# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Who may edit a card: the creator, two levels of their managers, owners and admins (#15765)."""

from __future__ import annotations

import uuid
from typing import AsyncIterator, Optional

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import delete, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from api.user_management.dependencies import get_current_user, require_org_context
from llc.api.contacts import router as contacts_router
from llc.api.project_grants import router as grants_router
from llc.deps import get_session
from llc.models.contact import LLCContact
from llc.models.enums import MembershipRole
from llc.models.membership import LLCCompanyMembership
from llc.models.project_grant import LLCProjectGrant
from llc.models.project_team import LLCProjectMember
from llc.models.sprint import LLCProject
from llc.services.card_authz import CardAccess, CardRef, authority_set, lock_card_rights, may_edit_card
from llc.services.project_team import ProjectTeamService
from llc.services.reporting_line import Holder
from llc.tests import _e2e_harness as harness
from llc.tests.test_llc_org_chart import session_factory  # noqa: F401
from llc.tests.test_project_team_15766 import (  # noqa: F401
    ADMIN,
    _company,
    _no_redis,
    _set_line,
    _team,
    seed_agent,
    seed_person,
    seed_project,
)
from user_management.models.base import Base
from user_management.services import TenantContext


@pytest_asyncio.fixture
async def engine() -> AsyncIterator:
    """The loop schema plus project members and grants; the imported ``session_factory`` uses it."""
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(eng)
    tables = [LLCProjectMember.__table__, LLCProjectGrant.__table__]
    for table in tables:
        harness._scrub_pg_server_defaults(table)
        harness._clientside_timestamps(table)
    async with eng.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
    yield eng
    await eng.dispose()


def client_for(factory, company: uuid.UUID, user: uuid.UUID) -> httpx.AsyncClient:  # noqa: ANN001
    app = FastAPI()
    app.include_router(contacts_router, prefix="/api/llc")
    app.include_router(grants_router, prefix="/api/llc")

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(user)}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=company, user_id=user, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def seed_card(factory, company, creator: Optional[Holder], project=None) -> uuid.UUID:  # noqa: ANN001
    card = uuid.uuid4()
    async with factory() as session:
        creator_id = None if creator is None else creator.id
        session.add(
            LLCContact(id=card, company_id=company, full_name="Card", created_by_user_id=creator_id, project_id=project)
        )
        await session.commit()
    return card


async def patch_card(factory, company, card, actor: Holder) -> int:  # noqa: ANN001
    async with client_for(factory, company, actor.id) as client:
        response = await client.patch(f"/api/llc/contacts/{company}/{card}", json={"role_title": "edited"})
    return response.status_code


async def reason(factory, company, actor: Holder, creator: Optional[Holder], project=None) -> str:  # noqa: ANN001
    card = CardRef(entity_type="contact", company_id=company, created_by=creator, project_id=project)
    async with factory() as session:
        return (await may_edit_card(session, company, actor.id, card)).reason


async def _authority(factory, company, subject: Holder) -> dict:  # noqa: ANN001
    async with factory() as session:
        return await authority_set(session, company, subject)


async def _people(factory, company, count: int) -> list[Holder]:  # noqa: ANN001
    return [await seed_person(factory, company) for _ in range(count)]


@pytest.mark.asyncio
async def test_creator_and_two_levels_may_edit_nobody_else(session_factory):  # noqa: F811
    company = await _company(session_factory)
    creator, first, second, third, stranger = await _people(session_factory, company, 5)
    for subject, manager in ((creator, first), (first, second), (second, third)):
        await _set_line(session_factory, company, subject, manager)
    card = await seed_card(session_factory, company, creator)
    outsider = Holder("user", uuid.uuid4())

    codes = [
        await patch_card(session_factory, company, card, actor)
        for actor in (creator, first, second, Holder("user", ADMIN), third, stranger, outsider)
    ]

    assert codes == [200, 200, 200, 200, 403, 403, 403]


@pytest.mark.asyncio
async def test_a_report_cannot_edit_a_managers_card(session_factory):  # noqa: F811
    company = await _company(session_factory)
    report, boss, member, manager = await _people(session_factory, company, 4)
    await _set_line(session_factory, company, report, boss)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, members=[member])

    assert await reason(session_factory, company, report, boss) == "no_right"
    assert await reason(session_factory, company, member, manager) == "no_right"


@pytest.mark.asyncio
async def test_depth_stops_at_two_on_a_mixed_chain(session_factory):  # noqa: F811
    """Manager at one, their line manager and the lead at two; nothing above either."""
    company = await _company(session_factory)
    member, manager, lead, boss, top, head = await _people(session_factory, company, 6)
    await _set_line(session_factory, company, manager, boss)
    await _set_line(session_factory, company, boss, top)
    await _set_line(session_factory, company, lead, head)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, lead=lead, members=[member])

    assert await _authority(session_factory, company, member) == {manager: 1, boss: 2, lead: 2}


@pytest.mark.asyncio
async def test_a_project_manager_has_the_lead_above_them(session_factory):  # noqa: F811
    company = await _company(session_factory)
    manager, lead = await _people(session_factory, company, 2)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, lead=lead)

    assert await _authority(session_factory, company, manager) == {lead: 1}


@pytest.mark.asyncio
async def test_both_project_lines_count_and_the_walk_ends_on_a_cycle(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member, one, two, lead_one, lead_two = await _people(session_factory, company, 5)
    for manager, lead in ((one, lead_one), (two, lead_two)):
        project = await seed_project(session_factory, company)
        await _team(session_factory, company, project, manager=manager, lead=lead, members=[member])
    back = await seed_project(session_factory, company)
    await _team(session_factory, company, back, manager=member, members=[one])

    assert await _authority(session_factory, company, member) == {one: 1, two: 1, lead_one: 2, lead_two: 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["remove_member", "completed"])
async def test_the_right_lapses_with_the_project_line(session_factory, change: str):  # noqa: F811
    company = await _company(session_factory)
    member, manager, lead = await _people(session_factory, company, 3)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, lead=lead, members=[member])
    assert await reason(session_factory, company, manager, member) == "manager_depth_1"
    assert await reason(session_factory, company, lead, member) == "manager_depth_2"

    async with session_factory() as session:
        if change == "completed":
            (await session.get(LLCProject, project)).status = "completed"
        else:
            service = ProjectTeamService()
            (row,) = (await service.team(session, company, project)).members
            await service.remove_member(session, company, project, row.id, actor_user_id=ADMIN)
        await session.commit()

    assert await reason(session_factory, company, manager, member) == "no_right"
    assert await reason(session_factory, company, lead, member) == "no_right"


@pytest.mark.asyncio
@pytest.mark.parametrize("position", ["manager", "lead"])
async def test_a_project_line_against_line_management_grants_nothing(session_factory, position: str):  # noqa: F811
    """The card's creator manages *below*; naming *below* above them on a project gives no authority back."""
    company = await _company(session_factory)
    creator, below, other = await _people(session_factory, company, 3)
    await _set_line(session_factory, company, below, creator)
    project = await seed_project(session_factory, company)
    team = {"manager": below} if position == "manager" else {"manager": other, "lead": below}
    await _team(session_factory, company, project, members=[creator], **team)

    assert await reason(session_factory, company, below, creator) == "no_right"


@pytest.mark.asyncio
async def test_a_manager_who_left_counts_for_nothing(session_factory):  # noqa: F811
    company = await _company(session_factory)
    creator, first, second, lead = await _people(session_factory, company, 4)
    await _set_line(session_factory, company, creator, first)
    await _set_line(session_factory, company, first, second)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=first, lead=lead, members=[creator])

    async with session_factory() as session:
        await session.execute(delete(LLCCompanyMembership).where(LLCCompanyMembership.user_id == first.id))
        await session.commit()

    assert await _authority(session_factory, company, creator) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("subject_kind", ["user", "agent"])
@pytest.mark.parametrize("manager_kind", ["user", "agent"])
async def test_agents_and_people_alike(session_factory, subject_kind, manager_kind):  # noqa: F811
    company = await _company(session_factory)
    seed = {"user": seed_person, "agent": seed_agent}
    subject = await seed[subject_kind](session_factory, company)
    manager = await seed[manager_kind](session_factory, company)
    top = await seed_person(session_factory, company)
    await _set_line(session_factory, company, subject, manager)
    await _set_line(session_factory, company, manager, top)

    assert await _authority(session_factory, company, subject) == {manager: 1, top: 2}


@pytest.mark.asyncio
async def test_a_card_with_no_creator_is_for_owners_and_admins(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member = await seed_person(session_factory, company)
    owner = await seed_person(session_factory, company, MembershipRole.OWNER.value)
    card = await seed_card(session_factory, company, None)

    assert await patch_card(session_factory, company, card, member) == 403
    assert await patch_card(session_factory, company, card, owner) == 200
    assert await patch_card(session_factory, company, card, Holder("user", ADMIN)) == 200


@pytest.mark.asyncio
async def test_reads_say_which_cards_the_caller_may_edit(session_factory):  # noqa: F811
    company = await _company(session_factory)
    report, boss = await _people(session_factory, company, 2)
    await _set_line(session_factory, company, report, boss)
    mine = await seed_card(session_factory, company, report)
    theirs = await seed_card(session_factory, company, boss)

    async with client_for(session_factory, company, report.id) as client:
        rows = (await client.get(f"/api/llc/contacts/{company}")).json()

    assert {row["id"]: row["can_edit"] for row in rows} == {str(mine): True, str(theirs): False}


@pytest.mark.asyncio
async def test_the_rights_are_locked_membership_first_then_projects_and_lines(session_factory):  # noqa: F811
    company, seen = await _company(session_factory), []
    async with session_factory() as session:
        event.listen(session.sync_session, "do_orm_execute", lambda state: seen.append(state.statement))
        await lock_card_rights(session, company, ADMIN)

    sql = [str(statement.compile(dialect=postgresql.dialect())).rstrip() for statement in seen]
    assert [text.split("FROM ")[1].split()[0] for text in sql] == [
        "llc_company_memberships",
        "llc_projects",
        "llc_reporting_lines",
    ]
    assert sql[0].endswith("FOR UPDATE")
    assert all(text.endswith("FOR SHARE") for text in sql[1:])


@pytest.mark.asyncio
async def test_a_list_asks_once_per_project(session_factory, engine):  # noqa: F811
    company = await _company(session_factory)
    author, reader = await _people(session_factory, company, 2)
    project = await seed_project(session_factory, company)
    cards = [await seed_card(session_factory, company, author, project) for _ in range(2)]
    asked: list[str] = []

    def _watch(_conn, _cursor, statement, *_rest):  # noqa: ANN001, ANN202
        if "FROM llc_project_grants" in statement:
            asked.append(statement)

    async with session_factory() as session:
        access = CardAccess(company, reader.id, platform_admin=False)
        event.listen(engine.sync_engine, "before_cursor_execute", _watch)
        try:
            for card in cards:
                ref = CardRef(entity_type="contact", company_id=company, created_by=author, project_id=project)
                assert (await access.decide(session, ref)).allowed is False, card
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _watch)

    assert len(asked) == 1
