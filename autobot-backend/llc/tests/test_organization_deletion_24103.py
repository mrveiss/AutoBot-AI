# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An organization is deleted in the same way as its company, and one that is off runs no agents (#24103)."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from api.user_management.organizations import delete_organization
from autobot_shared import after_commit
from autobot_shared.user_management import organization_service as shared_service
from autobot_shared.user_management.base_service import TenantContext
from llc.kb.collections import KbCollectionManager
from llc.models.company import CompanyCreate
from llc.models.contact import LLCContact
from llc.scheduler import dispatch_gate
from llc.services.company import CompanyHasChildrenError, CompanyNotFoundError, CompanyService
from llc.services.company_ceo import CompanyCEOService
from llc.services.contact import ContactService
from llc.services.delete_guard import keep_company
from llc.tests import test_llc_org_chart as _org_chart_harness
from models.agent_org import AgentOrgNode, OrgRole
from module_connections import ORGANIZATION_DELETION, connections
from user_management.models.organization import Organization
from user_management.services.organization_service import (
    OrganizationDeletionRefusedError,
    OrganizationNotFoundError,
    OrganizationService,
)

_BOTH = pytest.mark.parametrize("way", ["user management", "company"])

# The SQLite harness fixtures, re-exported so pytest finds them in this module.
engine = _org_chart_harness.engine
session_factory = _org_chart_harness.session_factory


@pytest.fixture(autouse=True)
def dropped(monkeypatch) -> list:
    """The dropped knowledge collections. The sign-ins the user management ends are tested with #20443."""
    names: list = []

    async def _drop(self, entity_type, entity_id, suffix=None):  # noqa: ANN001
        names.append(self.collection_name(entity_type, entity_id, suffix))
        return True

    monkeypatch.setattr(KbCollectionManager, "drop_collection", _drop)
    monkeypatch.setattr(shared_service, "queue_member_token_revocation", AsyncMock(return_value={}))
    monkeypatch.setattr(shared_service, "defer_until_commit", MagicMock())
    monkeypatch.setattr(OrganizationService, "_audit_log", AsyncMock())
    return names


async def _company(session_factory, parent: uuid.UUID | None = None) -> uuid.UUID:  # noqa: ANN001
    """A company with one agent that wakes by itself, and one contact."""
    async with session_factory() as session:
        slug = f"acme-{uuid.uuid4().hex[:8]}"
        org = Organization(id=uuid.uuid4(), name="Acme", slug=slug, settings={}, parent_org_id=parent)
        session.add(org)
        await session.flush()
        agent = {
            "agent_id": f"bot-{slug}",
            "name": "Bot",
            "org_role": OrgRole.WORKER.value,
            "adapter_type": "claude_code",
        }
        session.add(AgentOrgNode(id=uuid.uuid4(), company_id=org.id, heartbeat_enabled=True, **agent))
        await ContactService().create(session, org.id, "Ada Lovelace", email="ada@supplier.example.com")
        await session.commit()
        return org.id


async def _delete(session_factory, org_id: uuid.UUID, way: str) -> None:  # noqa: ANN001
    async with session_factory() as session:
        if way == "company":
            await CompanyService(session).delete(org_id)
        else:
            await OrganizationService(session, TenantContext(is_platform_admin=True)).delete_organization(org_id)
        await session.commit()
        await asyncio.gather(*after_commit.after_commit_tasks)


async def _left(session_factory, org_id: uuid.UUID) -> tuple[bool, int, int]:  # noqa: ANN001
    """Whether the organization is there, how many of its agents wake by themselves, and its contacts."""

    def count(model, *where):  # noqa: ANN001, ANN202
        return sa.select(sa.func.count()).select_from(model).where(model.company_id == org_id, *where)

    async with session_factory() as session:
        org = await session.get(Organization, org_id)
        agents = await session.scalar(count(AgentOrgNode, AgentOrgNode.heartbeat_enabled.is_(True)))
        return org.deleted_at is None, agents, await session.scalar(count(LLCContact))


@pytest.mark.asyncio
@_BOTH
async def test_its_agents_stop_and_its_contacts_go(session_factory, dropped, way) -> None:  # noqa: ANN001
    company, other = await _company(session_factory), await _company(session_factory)

    await _delete(session_factory, company, way)

    assert await _left(session_factory, company) == (False, 0, 0)
    assert await _left(session_factory, other) == (True, 1, 1)
    if way == "user management":  # for the company's own route: test_company_crud_authz_12233.py
        assert len(set(dropped)) == 3 and all(company.hex in name.replace("-", "") for name in dropped)


@pytest.mark.asyncio
@_BOTH
async def test_it_is_refused_while_a_child_company_is_active(session_factory, dropped, way) -> None:  # noqa: ANN001
    company = await _company(session_factory)
    child = await _company(session_factory, parent=company)

    with pytest.raises(CompanyHasChildrenError):
        await _delete(session_factory, company, way)
    assert await _left(session_factory, company) == (True, 1, 1) and dropped == []

    await _delete(session_factory, child, way)
    await _delete(session_factory, company, way)
    assert await _left(session_factory, company) == (False, 0, 0)


@pytest.mark.asyncio
@_BOTH
async def test_a_step_that_fails_deletes_nothing(session_factory, dropped, monkeypatch, way) -> None:  # noqa: ANN001
    company = await _company(session_factory)
    monkeypatch.setattr(CompanyCEOService, "_retire", AsyncMock(side_effect=RuntimeError("no database")))

    with pytest.raises(RuntimeError, match="no database"):
        await _delete(session_factory, company, way)

    assert await _left(session_factory, company) == (True, 1, 1) and dropped == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hard_delete", [False, True])
async def test_a_package_that_cannot_be_loaded_refuses_it(monkeypatch, hard_delete) -> None:  # noqa: ANN001
    monkeypatch.setattr(connections, "_targets", {ORGANIZATION_DELETION: "llc.no_such_module:nothing"})
    org = MagicMock(deleted_at=None, is_active=True)
    service = OrganizationService(AsyncMock(), TenantContext(is_platform_admin=True))
    monkeypatch.setattr(service, "get_organization", AsyncMock(return_value=org))

    with pytest.raises(OrganizationDeletionRefusedError):
        await service.delete_organization(uuid.uuid4(), hard_delete=hard_delete)

    assert org.is_active is True and org.deleted_at is None
    service.session.delete.assert_not_called()


@pytest.mark.asyncio
async def test_a_permanent_delete_goes_through_the_steps_first(
    session_factory, dropped, monkeypatch
) -> None:  # noqa: ANN001
    """The row itself goes on PostgreSQL: tests/migrations/test_organization_hard_delete_24103.py."""
    company = await _company(session_factory)
    found: list = []

    async with session_factory() as session:

        async def _row_goes(org) -> None:  # noqa: ANN001
            awake = sa.select(sa.func.count()).where(AgentOrgNode.heartbeat_enabled.is_(True))
            contacts = sa.select(sa.func.count()).select_from(LLCContact)
            found.append((org.id, await session.scalar(awake), await session.scalar(contacts)))

        monkeypatch.setattr(session, "delete", _row_goes)
        service = OrganizationService(session, TenantContext(is_platform_admin=True))
        await service.delete_organization(company, hard_delete=True)
        assert dropped == [], "the knowledge goes only once the deletion is committed"
        await session.commit()
        await asyncio.gather(*after_commit.after_commit_tasks)

    assert found == [(company, 0, 0)] and len(set(dropped)) == 3


@pytest.mark.asyncio
async def test_a_deleted_company_takes_no_child_and_no_contact(session_factory, dropped) -> None:  # noqa: ANN001
    """While it is being deleted: tests/migrations/test_company_deletion_race_24103.py."""
    company, other = await _company(session_factory), await _company(session_factory)
    await _delete(session_factory, company, "company")

    async with session_factory() as session:
        with pytest.raises(CompanyNotFoundError):
            await CompanyService(session).create(CompanyCreate(name="Late", slug="late", parent_org_id=company))
        with pytest.raises(HTTPException) as refused:
            await keep_company(session, company)
        await keep_company(session, other)

    assert (refused.value.status_code, refused.value.detail) == (404, "Company not found")


@pytest.mark.asyncio
async def test_without_such_a_package_there_is_nothing_to_do(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(connections, "_targets", {})
    monkeypatch.setattr(connections, "_unreadable", False)
    session = AsyncMock()

    await OrganizationService(session).before_deletion(uuid.uuid4())

    assert session.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [CompanyHasChildrenError("internal"), OrganizationDeletionRefusedError("internal")])
async def test_the_route_says_why_it_refuses(refusal) -> None:  # noqa: ANN001
    service = AsyncMock(delete_organization=AsyncMock(side_effect=refusal))

    with pytest.raises(HTTPException) as answer:
        await delete_organization(uuid.uuid4(), hard_delete=False, org_service=service)

    assert (answer.value.status_code, answer.value.detail) == (409, type(refusal).public_detail)


async def _gate(session, company: uuid.UUID, agent: str | None) -> str | None:  # noqa: ANN001
    """What the gate says with no pause flag set and money left."""
    redis = AsyncMock(exists=AsyncMock(return_value=0))
    budget = MagicMock(check_budget=AsyncMock(return_value=(0, False, False)))
    with (
        patch.object(dispatch_gate, "get_async_redis_client", AsyncMock(return_value=redis)),
        patch.object(dispatch_gate, "get_budget_service", lambda: budget),
    ):
        return await dispatch_gate.agent_ref_block_reason(session, agent, company)


@pytest.mark.asyncio
@pytest.mark.parametrize("assigned", [True, False], ids=["an agent", "work without an agent"])
@pytest.mark.parametrize("state", ["on", "deactivated", "deleted", "gone"])
async def test_only_an_organization_that_is_on_runs_agents(session_factory, state, assigned) -> None:  # noqa: ANN001
    """The agents of one that is off keep their settings, so they go on when it is turned on again."""
    company = await _company(session_factory)
    row = Organization.id == company
    change = {
        "deactivated": sa.update(Organization).where(row).values(is_active=False),
        "deleted": sa.update(Organization).where(row).values(deleted_at=sa.func.now()),
        "gone": sa.delete(Organization).where(row),
    }
    async with session_factory() as session:
        if state in change:
            await session.execute(change[state])
        node = (await session.execute(sa.select(AgentOrgNode).where(AgentOrgNode.company_id == company))).scalar_one()
        reason = await _gate(session, company, node.agent_id if assigned else None)

    assert (reason is None) is (state == "on"), reason
    assert node.heartbeat_enabled is True


@pytest.mark.asyncio
async def test_deleting_it_again_repeats_no_step(session_factory, dropped) -> None:  # noqa: ANN001
    """The second call only ends the sign-ins again (#20443); its company is no longer there to be prepared."""
    company = await _company(session_factory)
    await _delete(session_factory, company, "user management")
    dropped.clear()

    await _delete(session_factory, company, "user management")

    assert await _left(session_factory, company) == (False, 0, 0) and dropped == []


@pytest.mark.asyncio
async def test_a_deletion_that_lost_the_race_finds_nothing(session_factory, dropped) -> None:  # noqa: ANN001
    """Another request deleted it while this one waited for the row: "not found" for the route, not an error."""
    company = await _company(session_factory)
    await _delete(session_factory, company, "company")
    dropped.clear()

    async with session_factory() as session:
        with pytest.raises(OrganizationNotFoundError):
            await OrganizationService(session).before_deletion(company)
    assert dropped == []
