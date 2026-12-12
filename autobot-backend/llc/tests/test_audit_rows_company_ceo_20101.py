# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The CEO designation's mutators write their activity row, naming the acting user (#20101)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa

from llc.models.activity import LLCActivityLog
from llc.models.company import CompanyCreate, CompanyUpdate
from llc.models.enums import MembershipRole, RoleHolderType
from llc.services.actor import ActivityRecordError
from llc.services.company import CompanyService
from llc.services.company_ceo import CompanyCEOService, default_ceo_slug
from llc.services.membership_service import MembershipService
from llc.services.portability_ceo import settle_imported_ceo
from llc.tests import test_llc_org_chart as _org_chart_harness
from models.agent_org import AgentOrgNode

USER = uuid.uuid4()
engine = _org_chart_harness.engine
session_factory = _org_chart_harness.session_factory


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):  # noqa: ANN001, ANN202
    monkeypatch.setattr("llc.services.activity_log.get_async_redis_client", AsyncMock(return_value=None))
    with patch("live_event_manager.publish_live_event", AsyncMock()):
        yield


async def _create(session_factory, name: str, parent: uuid.UUID | None = None) -> uuid.UUID:  # noqa: ANN001
    async with session_factory() as session:
        data = CompanyCreate(name=name, slug=name.lower(), parent_org_id=parent)
        org = await CompanyService(session).create(data, actor_user_id=str(USER))
        await MembershipService().add_member(session, str(org.id), str(USER), MembershipRole.OWNER)
        await session.commit()
        return org.id


async def _rows(session_factory, action: str) -> list[LLCActivityLog]:  # noqa: ANN001
    async with session_factory() as session:
        stmt = sa.select(LLCActivityLog).where(LLCActivityLog.action == action)
        return list((await session.execute(stmt)).scalars())


def _by_user(rows: list[LLCActivityLog], company: uuid.UUID) -> LLCActivityLog:
    (row,) = rows
    assert (row.actor_type, row.actor_user_id, row.company_id) == ("user", USER, company)
    return row


async def test_creating_a_company_writes_the_ceo_set_row_naming_its_creator(session_factory):  # noqa: ANN001
    company = await _create(session_factory, "Acme")
    row = _by_user(await _rows(session_factory, "company_ceo.set"), company)
    assert row.after_state["holder_type"] == RoleHolderType.AGENT.value


async def test_set_ceo_and_clear_each_write_a_row(session_factory):  # noqa: ANN001
    company = await _create(session_factory, "Acme")
    async with session_factory() as session:
        svc = CompanyCEOService()
        await svc.set_ceo(session, company, RoleHolderType.USER.value, USER, actor_user_id=str(USER))
        await session.commit()
        assert await svc.clear(session, company, actor_user_id=str(USER))
        assert not await svc.clear(session, company, actor_user_id=str(USER))
        await session.commit()
    created, replaced = sorted(await _rows(session_factory, "company_ceo.set"), key=lambda r: r.occurred_at)
    assert created.before_state is None  # provisioned at creation: nothing was replaced
    assert replaced.before_state["holder_type"] == "agent" and replaced.after_state["holder_id"] == str(USER)
    cleared = _by_user(await _rows(session_factory, "company_ceo.cleared"), company)
    assert cleared.after_state == {"holder_type": "user", "holder_id": str(USER)}


async def test_provision_default_without_a_user_is_the_systems_act(session_factory):  # noqa: ANN001
    company = uuid.uuid4()
    async with session_factory() as session:
        await CompanyCEOService().provision_default(session, company)
        await session.commit()
    (row,) = await _rows(session_factory, "company_ceo.set")
    assert (row.actor_type, row.actor_user_id, row.company_id) == ("system", None, company)


async def test_demoting_a_company_writes_one_cleared_and_one_retired_row(session_factory):  # noqa: ANN001
    """``sync_with_parent`` writes nothing itself: the rows are ``clear``'s and ``_retire``'s, once each."""
    parent = await _create(session_factory, "Parent")
    company = await _create(session_factory, "Acme")
    async with session_factory() as session:
        await CompanyService(session).update(company, CompanyUpdate(parent_org_id=parent), actor_user_id=USER)
        await session.commit()
    _by_user(await _rows(session_factory, "company_ceo.cleared"), company)
    retired = _by_user(await _rows(session_factory, "company_ceo.retired"), company)
    assert retired.after_state == {"status": "inactive", "heartbeat_enabled": False}


async def test_soft_deleting_a_company_audits_the_ceo_retire_step(session_factory):  # noqa: ANN001
    company = await _create(session_factory, "Acme")
    async with session_factory() as session:
        await CompanyCEOService().stop_company_heartbeats(session, company, str(USER))
        await session.commit()
    _by_user(await _rows(session_factory, "company_ceo.cleared"), company)
    _by_user(await _rows(session_factory, "company_ceo.retired"), company)


async def test_a_failed_audit_write_fails_set_ceo_and_leaves_no_designation(session_factory):  # noqa: ANN001
    company = await _create(session_factory, "Acme")
    svc = CompanyCEOService()
    async with session_factory() as session:
        await svc.clear(session, company, actor_user_id=str(USER))
        await session.commit()
    svc.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    async with session_factory() as session:
        slug = default_ceo_slug(company)
        node = (await session.execute(sa.select(AgentOrgNode).where(AgentOrgNode.agent_id == slug))).scalar_one()
        with pytest.raises(ActivityRecordError):
            await svc.set_ceo(session, company, RoleHolderType.AGENT.value, node.id)
        await session.rollback()
        assert await svc.designation(session, company) is None


async def test_an_import_names_the_user_who_ran_it_on_the_ceo_row(session_factory):  # noqa: ANN001
    company = uuid.uuid4()
    async with session_factory() as session:
        await settle_imported_ceo(session, {"company": {}}, company, {}, actor_user_id=str(USER))
        await session.commit()
    _by_user(await _rows(session_factory, "company_ceo.set"), company)
