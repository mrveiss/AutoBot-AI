# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A project's manager and lead sit above its members without touching line management (#15766)."""

from __future__ import annotations

import uuid
from typing import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from llc.models.activity import LLCActivityLog
from llc.models.enums import MembershipRole
from llc.models.membership import LLCCompanyMembership
from llc.models.project_team import LLCProjectMember
from llc.models.reporting_line import LLCReportingLine
from llc.models.sprint import LLCProject
from llc.services.company_os.errors import CompanyOsError, CompanyOsNotFound
from llc.services.project_team import ProjectEdge, ProjectTeamService
from llc.services.reporting_line import Holder, ReportingLineService
from llc.tests import _e2e_harness as harness
from llc.tests.test_llc_org_chart import _seed_org_node, app, client, session_factory  # noqa: F401
from models.agent_org import AgentOrgNode
from user_management.models.base import Base

ADMIN = uuid.uuid4()


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", AsyncMock(return_value=None))
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


@pytest_asyncio.fixture
async def engine() -> AsyncIterator:
    """The loop schema plus project members; the imported ``session_factory`` and ``app`` fixtures use it."""
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(eng)
    table = LLCProjectMember.__table__
    harness._scrub_pg_server_defaults(table)
    harness._clientside_timestamps(table)
    async with eng.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[table]))
    yield eng
    await eng.dispose()


async def seed_person(factory, company: uuid.UUID, role: str = MembershipRole.MEMBER.value) -> Holder:  # noqa: ANN001
    user_id = ADMIN if role == MembershipRole.ADMIN.value else uuid.uuid4()
    async with factory() as session:
        session.add(LLCCompanyMembership(id=uuid.uuid4(), company_id=company, user_id=user_id, role=role))
        await session.commit()
    return Holder(type="user", id=user_id)


async def seed_agent(factory, company: uuid.UUID) -> Holder:  # noqa: ANN001
    node_id = uuid.uuid4()
    async with factory() as session:
        session.add(AgentOrgNode(id=node_id, agent_id=str(node_id), name="Agent", company_id=company))
        await session.commit()
    return Holder(type="agent", id=node_id)


async def seed_project(factory, company: uuid.UUID) -> uuid.UUID:  # noqa: ANN001
    async with factory() as session:
        project_id = uuid.uuid4()
        session.add(LLCProject(id=project_id, company_id=company, name="P", status="in_progress"))
        await session.commit()
    return project_id


async def _company(factory) -> uuid.UUID:  # noqa: ANN001
    company = uuid.uuid4()
    await seed_person(factory, company, MembershipRole.ADMIN.value)
    return company


async def _team(factory, company, project, *, manager=None, lead=None, members=()) -> None:  # noqa: ANN001
    service = ProjectTeamService()
    async with factory() as session:
        if manager is not None:
            await service.set_manager(session, company, project, manager, actor_user_id=ADMIN)
        if lead is not None:
            await service.set_lead(session, company, project, lead, actor_user_id=ADMIN)
        for member in members:
            await service.add_member(session, company, project, member, actor_user_id=ADMIN)
        await session.commit()


async def _edges(factory, company, holder) -> list[ProjectEdge]:  # noqa: ANN001
    async with factory() as session:
        return await ProjectTeamService().project_edges_of(session, company, holder)


async def _all(factory, model) -> list:  # noqa: ANN001
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())


async def _set_line(factory, company, subject, manager) -> None:  # noqa: ANN001
    async with factory() as session:
        await ReportingLineService().set_line(
            session, company_id=company, subject=subject, manager=manager, actor_user_id=ADMIN
        )
        await session.commit()


async def _line_manager(factory, company, holder) -> Holder:  # noqa: ANN001
    async with factory() as session:
        return (await ReportingLineService().chain_up(session, company, holder)).managers[0]


@pytest.mark.asyncio
async def test_a_member_gains_a_project_manager_and_keeps_the_line_manager(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member, boss, manager = [await seed_person(session_factory, company) for _ in range(3)]
    await _set_line(session_factory, company, member, boss)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, members=[member])

    assert [e.manager for e in await _edges(session_factory, company, member)] == [manager]
    assert await _line_manager(session_factory, company, member) == boss
    assert len(await _all(session_factory, LLCReportingLine)) == 1

    async with session_factory() as session:
        await ProjectTeamService().set_manager(session, company, project, None, actor_user_id=ADMIN)
        await session.commit()
    assert [e.manager for e in await _edges(session_factory, company, member)] == [None]
    assert await _line_manager(session_factory, company, member) == boss


@pytest.mark.asyncio
async def test_the_org_chart_is_identical_after_a_project_line(app, client, session_factory):  # noqa: F811
    company = await _company(session_factory)
    app.state.tenant.update(org_id=str(company))
    await _seed_org_node(session_factory, company, name="Boss")
    await _seed_org_node(session_factory, company, name="Worker")
    nodes = {n.name: Holder("agent", n.id) for n in await _all(session_factory, AgentOrgNode)}
    project = await seed_project(session_factory, company)
    url = f"/api/llc/companies/{company}/org-chart"
    before = await client.get(url)

    await _team(session_factory, company, project, manager=nodes["Boss"], members=[nodes["Worker"]])
    after = await client.get(url)

    assert before.status_code == 200, before.text
    assert after.json() == before.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["completed", "cancelled", "archived", "deleted"])
async def test_an_ended_project_contributes_no_edge(session_factory, ending: str):  # noqa: F811
    company = await _company(session_factory)
    member, manager = [await seed_person(session_factory, company) for _ in range(2)]
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, members=[member])
    assert len(await _edges(session_factory, company, member)) == 1

    async with session_factory() as session:
        row = await session.get(LLCProject, project)
        if ending == "deleted":
            await session.delete(row)
        elif ending == "archived":
            row.lifecycle_state = "archived"
        else:
            row.status = ending
        await session.commit()

    assert await _edges(session_factory, company, member) == []


@pytest.mark.asyncio
async def test_adding_a_member_places_them_under_the_manager_with_no_reporting_write(session_factory):  # noqa: F811
    company = await _company(session_factory)
    manager, member = [await seed_person(session_factory, company) for _ in range(2)]
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager)

    await _team(session_factory, company, project, members=[member])

    assert [e.manager for e in await _edges(session_factory, company, member)] == [manager]
    assert await _all(session_factory, LLCReportingLine) == []
    assert sorted(r.action for r in await _all(session_factory, LLCActivityLog)) == [
        "project.manager_set",
        "project.member_added",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("member_kind", ["user", "agent"])
@pytest.mark.parametrize("manager_kind", ["user", "agent"])
async def test_agents_and_people_are_placed_identically(session_factory, member_kind, manager_kind):  # noqa: F811
    company = await _company(session_factory)
    seed = {"user": seed_person, "agent": seed_agent}
    member = await seed[member_kind](session_factory, company)
    manager = await seed[manager_kind](session_factory, company)
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, members=[member])

    assert await _edges(session_factory, company, member) == [ProjectEdge(project, manager, None)]


@pytest.mark.asyncio
async def test_a_lead_with_no_company_role_is_accepted(session_factory):  # noqa: F811
    """A plain member holding no role in the company leads, above a manager and a member."""
    company = await _company(session_factory)
    lead, manager, member = [await seed_person(session_factory, company) for _ in range(3)]
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, lead=lead, members=[member])

    assert await _edges(session_factory, company, member) == [ProjectEdge(project, manager, lead)]


@pytest.mark.asyncio
async def test_the_project_chain_is_two_deep(session_factory):  # noqa: F811
    """Manager, then lead, and nothing a project adds above either."""
    company = await _company(session_factory)
    lead, manager, member = [await seed_person(session_factory, company) for _ in range(3)]
    project = await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, lead=lead, members=[member])

    (edge,) = await _edges(session_factory, company, member)
    assert (edge.manager, edge.lead) == (manager, lead)
    assert await _edges(session_factory, company, manager) == []
    assert await _edges(session_factory, company, lead) == []


@pytest.mark.asyncio
async def test_a_line_manager_change_shows_in_every_project(session_factory):  # noqa: F811
    """A project keeps no copy of the line, so there is nothing for a change to miss."""
    company = await _company(session_factory)
    member, old, new, manager = [await seed_person(session_factory, company) for _ in range(4)]
    await _set_line(session_factory, company, member, old)
    projects = [await seed_project(session_factory, company) for _ in range(2)]
    for project in projects:
        await _team(session_factory, company, project, manager=manager, members=[member])
    before = await _edges(session_factory, company, member)

    await _set_line(session_factory, company, member, new)

    assert await _line_manager(session_factory, company, member) == new
    assert await _edges(session_factory, company, member) == before
    stored = await _all(session_factory, LLCProject) + await _all(session_factory, LLCProjectMember)
    held = {getattr(row, column.key) for row in stored for column in row.__table__.columns}
    assert not {old.id, new.id} & held


@pytest.mark.asyncio
async def test_the_same_member_and_manager_twice_change_nothing(session_factory):  # noqa: F811
    company = await _company(session_factory)
    manager, member = [await seed_person(session_factory, company) for _ in range(2)]
    project = await seed_project(session_factory, company)
    for _ in range(2):
        await _team(session_factory, company, project, manager=manager, members=[member])

    assert len(await _all(session_factory, LLCProjectMember)) == 1
    assert len(await _all(session_factory, LLCActivityLog)) == 2


@pytest.mark.asyncio
async def test_another_companys_project_and_holder_are_refused(session_factory):  # noqa: F811
    company, other = await _company(session_factory), uuid.uuid4()
    stranger = await seed_person(session_factory, other)
    project = await seed_project(session_factory, company)
    theirs = await seed_project(session_factory, other)
    service = ProjectTeamService()
    async with session_factory() as session:
        with pytest.raises(CompanyOsError, match="does not belong"):
            await service.add_member(session, company, project, stranger, actor_user_id=ADMIN)
        with pytest.raises(CompanyOsNotFound):
            await service.team(session, company, theirs)
        with pytest.raises(CompanyOsNotFound):
            await service.set_manager(session, company, theirs, None, actor_user_id=ADMIN)


@pytest.mark.asyncio
async def test_setting_the_lead_clears_a_second_lead_column(session_factory):  # noqa: F811
    """A project can hold a person and an agent as lead; naming the person leaves only the person."""
    company = await _company(session_factory)
    person, agent = await seed_person(session_factory, company), await seed_agent(session_factory, company)
    project = await seed_project(session_factory, company)
    async with session_factory() as session:
        row = await session.get(LLCProject, project)
        row.lead_user_id, row.lead_agent_id = person.id, agent.id
        await session.commit()

    await _team(session_factory, company, project, lead=person)

    async with session_factory() as session:
        row = await session.get(LLCProject, project)
        assert (row.lead_user_id, row.lead_agent_id) == (person.id, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["set_manager", "add_member", "remove_member"])
async def test_a_write_locks_the_actors_membership_then_the_project(session_factory, write: str):  # noqa: F811
    company = await _company(session_factory)
    person = await seed_person(session_factory, company)
    project = await seed_project(session_factory, company)
    service, seen = ProjectTeamService(), []
    async with session_factory() as session:
        member = await service.add_member(session, company, project, person, actor_user_id=ADMIN)
        target = {"set_manager": person, "add_member": person, "remove_member": member.id}[write]
        event.listen(session.sync_session, "do_orm_execute", lambda state: seen.append(state.statement))
        await getattr(service, write)(session, company, project, target, actor_user_id=ADMIN)

    sql = [str(statement.compile(dialect=postgresql.dialect())) for statement in seen]
    membership = next(i for i, text in enumerate(sql) if "llc_company_memberships" in text)
    locked = next(i for i, text in enumerate(sql) if "FROM llc_projects" in text)
    assert sql[membership].rstrip().endswith("FOR UPDATE")
    assert sql[locked].rstrip().endswith("FOR NO KEY UPDATE")
    assert membership < locked
