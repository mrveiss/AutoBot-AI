# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every card made from now on records who made it; a card with no creator is nobody's (#15764)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import AsyncIterator
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.agent_org import UpsertOrgRequest, upsert_agent_org
from api.user_management.dependencies import get_current_user, require_org_context
from llc.api.agent_hires import _insert_direct_hire
from llc.api.agents import list_agents
from llc.api.company_os import router as company_os_router
from llc.api.contacts import router as contacts_router
from llc.deps import get_session
from llc.models.company_os import LLCProcess
from llc.models.contact import LLCContact
from llc.services import approval_hooks
from llc.services.agent_hire_service import HirePayload
from llc.services.card_authz import is_creator
from llc.services.company_ceo import CompanyCEOService
from llc.services.portability import PortabilityService
from llc.tests import _e2e_harness as harness
from models.agent_org import AgentOrgNode
from user_management.models.base import Base
from user_management.models.organization import Organization
from user_management.services import TenantContext

COMPANY, CREATOR, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):  # noqa: ANN001, ANN202
    no_redis = AsyncMock(return_value=None)
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", no_redis)
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", no_redis)
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


@pytest_asyncio.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(engine)
    extra = [LLCProcess.__table__]
    for table in extra:
        harness._scrub_pg_server_defaults(table)
        harness._clientside_timestamps(table)
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=extra))
    maker = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with maker() as session:
        session.add(
            Organization(
                id=COMPANY,
                name="Acme",
                slug=f"acme-{COMPANY.hex[:8]}",
                settings={},
                llc_status="active",
                issue_counter=0,
                budget_monthly_cents=0,
                spent_monthly_cents=0,
            )
        )
        await session.commit()
    yield maker
    await engine.dispose()


def _client(factory, user: uuid.UUID) -> httpx.AsyncClient:  # noqa: ANN001
    app = FastAPI()
    app.include_router(contacts_router, prefix="/api/llc")
    app.include_router(company_os_router, prefix="/api/llc")

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(user)}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=COMPANY, user_id=user, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _all(factory, model) -> list:  # noqa: ANN001
    async with factory() as session:
        return list((await session.execute(select(model))).scalars().all())


def _hire(slug: str) -> HirePayload:
    return HirePayload(
        agent_id=slug,
        agent_name=slug,
        org_role="worker",
        adapter_config={},
        model="m",
        instructions_file_path="i.md",
    )


@pytest.mark.asyncio
async def test_a_new_contact_records_the_session_user(factory):  # noqa: ANN001
    async with _client(factory, CREATOR) as client:
        made = await client.post(f"/api/llc/contacts/{COMPANY}", json={"full_name": "Ada"})
    async with _client(factory, OTHER) as client:
        seen = await client.get(f"/api/llc/contacts/{COMPANY}/{made.json()['id']}")
    assert made.status_code == 201, made.text
    (row,) = await _all(factory, LLCContact)
    assert (row.created_by_user_id, row.created_by_agent_id) == (CREATOR, None)
    assert (made.json()["is_creator"], seen.json()["is_creator"]) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True], ids=["direct", "approved"])
async def test_a_hired_agent_records_the_requester(factory, approved: bool):  # noqa: ANN001
    """An approved hire names who asked for the agent, not who approved it."""
    async with factory() as session:
        if approved:
            approval = SimpleNamespace(
                id=uuid.uuid4(),
                company_id=COMPANY,
                context=_hire("hired").model_dump(mode="json"),
                requested_by_agent=str(CREATOR),
            )
            await approval_hooks._hire_approved(session, approval, OTHER)
        else:
            await _insert_direct_hire(session, COMPANY, _hire("hired"), CREATOR)
        await session.commit()
    (node,) = await _all(factory, AgentOrgNode)
    assert node.created_by_user_id == CREATOR


@pytest.mark.asyncio
async def test_an_agent_registered_over_the_org_route_records_the_caller_once(factory):  # noqa: ANN001
    for user, name in ((CREATOR, "First"), (OTHER, "Renamed")):
        context = TenantContext(org_id=COMPANY, user_id=user, is_platform_admin=False)
        async with factory() as session:
            await upsert_agent_org(
                agent_id="registered", body=UpsertOrgRequest(name=name), context=context, session=session
            )
            await session.commit()
    (node,) = await _all(factory, AgentOrgNode)
    assert (node.name, node.created_by_user_id) == ("Renamed", CREATOR)


@pytest.mark.asyncio
async def test_the_default_ceo_records_whose_request_made_it(factory):  # noqa: ANN001
    async with factory() as session:
        await CompanyCEOService().provision_default(session, COMPANY, actor_user_id=str(CREATOR))
        await session.commit()
    (node,) = await _all(factory, AgentOrgNode)
    assert node.created_by_user_id == CREATOR


@pytest.mark.asyncio
async def test_an_imported_agent_records_the_importer_not_the_templates_people(factory):  # noqa: ANN001
    async def _stand_in(self, agent, company_id, secret_mapping, warnings, agent_id_map=None):  # noqa: ANN001, ANN202
        slug = (agent_id_map or {})[agent["agent_id"]]  # the real insert is PostgreSQL-only SQL
        self.session.add(AgentOrgNode(id=uuid.uuid4(), agent_id=slug, name=agent["name"], company_id=company_id))
        await self.session.flush()
        return slug

    template = {
        "schema_version": "1.0",
        "company": {"name": "Imported", "slug": "imported-15764"},
        "agents": [{"agent_id": "a", "name": "A", "created_by_user_id": str(OTHER)}],
    }
    async with factory() as session:
        with (
            patch.object(PortabilityService, "_agent_names_exist", AsyncMock(return_value=[])),
            patch.object(PortabilityService, "_import_agent", _stand_in),
        ):
            result = await PortabilityService(session).execute_import(template, actor_user_id=str(CREATOR))
        await session.commit()
    (slug,) = result["created_entities"]["agents"]
    (node,) = [n for n in await _all(factory, AgentOrgNode) if n.agent_id == slug]
    assert node.created_by_user_id == CREATOR


def test_a_null_creator_is_nobodys_card():
    assert is_creator(CREATOR, CREATOR) is True
    assert is_creator(CREATOR, OTHER) is False
    assert is_creator(None, CREATOR) is False
    assert is_creator(None, None) is False


@pytest.mark.asyncio
async def test_a_creator_in_the_body_is_refused(factory):  # noqa: ANN001
    async with _client(factory, CREATOR) as client:
        refused = await client.post(
            f"/api/llc/contacts/{COMPANY}", json={"full_name": "Eve", "created_by_user_id": str(OTHER)}
        )
        assert refused.status_code == 422
        assert await _all(factory, LLCContact) == []
        made = await client.post(f"/api/llc/contacts/{COMPANY}", json={"full_name": "Ada"})
        patched = await client.patch(
            f"/api/llc/contacts/{COMPANY}/{made.json()['id']}", json={"created_by_user_id": str(OTHER)}
        )
    assert patched.status_code == 422
    (row,) = await _all(factory, LLCContact)
    assert row.created_by_user_id == CREATOR


@pytest.mark.asyncio
async def test_reads_name_the_creator(factory):  # noqa: ANN001
    async with factory() as session:
        session.add(LLCContact(id=uuid.uuid4(), company_id=COMPANY, full_name="Old"))
        session.add(LLCContact(id=uuid.uuid4(), company_id=COMPANY, full_name="New", created_by_user_id=CREATOR))
        session.add(
            AgentOrgNode(id=uuid.uuid4(), agent_id="a", name="A", company_id=COMPANY, created_by_user_id=CREATOR)
        )
        session.add(
            LLCProcess(
                company_id=COMPANY,
                process_key="p1",
                name="Qualify",
                owner_role_id=uuid.uuid4(),
                required_skills=[],
                created_by=CREATOR,
            )
        )
        await session.commit()
    async with _client(factory, CREATOR) as client:
        contacts = (await client.get(f"/api/llc/contacts/{COMPANY}")).json()
        process = (await client.get("/api/llc/company-os/processes/p1")).json()
    context = TenantContext(org_id=COMPANY, user_id=CREATOR, is_platform_admin=False)
    async with factory() as session:
        (agent,) = await list_agents(company_id=str(COMPANY), session=session, _current_user={}, ctx=context)
    assert [(c["full_name"], c["created_by_user_id"], c["is_creator"]) for c in contacts] == [
        ("New", str(CREATOR), True),
        ("Old", None, False),
    ]
    assert process["created_by"] == str(CREATOR)
    assert agent["created_by_user_id"] == str(CREATOR)


@pytest.mark.asyncio
async def test_the_shared_directory_carries_no_creator(factory):  # noqa: ANN001
    """The directory spans companies; a card's creator is shown to its own company only."""
    async with _client(factory, CREATOR) as client:
        await client.post(f"/api/llc/contacts/{COMPANY}", json={"full_name": "Ada"})
        (own,) = (await client.get(f"/api/llc/contacts/{COMPANY}")).json()
        (shared,) = (await client.get("/api/llc/contacts/directory")).json()

    assert (own["created_by_user_id"], own["is_creator"]) == (str(CREATOR), True)
    assert (shared["created_by_user_id"], shared["created_by_agent_id"], shared["is_creator"]) == (None, None, False)


@pytest.mark.asyncio
async def test_the_agent_list_of_another_company_is_refused(factory):  # noqa: ANN001
    context = TenantContext(org_id=uuid.uuid4(), user_id=CREATOR, is_platform_admin=False)
    async with factory() as session:
        with pytest.raises(HTTPException) as refused:
            await list_agents(company_id=str(COMPANY), session=session, _current_user={}, ctx=context)

    assert refused.value.status_code == 404
