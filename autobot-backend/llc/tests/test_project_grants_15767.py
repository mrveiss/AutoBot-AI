# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A capability inside one project and nowhere else (#15767)."""

from __future__ import annotations

import uuid

import pytest

from api.user_management.dependencies import require_org_context
from autobot_shared.auth.permissions import Permission, role_has_permission
from llc.models.project_grant import LLCProjectGrant
from llc.models.sprint import LLCProject
from llc.models.work_item import LLCWorkItem
from llc.services.authz import NotAuthorisedError
from llc.services.membership_service import MembershipService
from llc.services.project_scope import (
    GRANTABLE_CAPABILITIES,
    MANAGER_READ_CAPABILITY,
    ProjectGrantService,
    holds_capability,
    project_of,
)
from llc.services.reporting_line import Holder, ReportingLineService
from llc.tests.test_card_edit_rule_15765 import (  # noqa: F401
    client_for,
    engine,
    patch_card,
    seed_card,
    session_factory,
)
from llc.tests.test_project_team_15766 import (  # noqa: F401
    ADMIN,
    _all,
    _company,
    _no_redis,
    _set_line,
    _team,
    seed_person,
    seed_project,
)
from user_management.models.organization import Organization
from user_management.services import TenantContext


async def _grant(factory, company, project, holder: Holder) -> uuid.UUID:  # noqa: ANN001
    async with factory() as session:
        row = await ProjectGrantService().issue(session, company, project, holder, "contact.write", actor_user_id=ADMIN)
        await session.commit()
    return row.id


async def _holds(factory, company, holder, project, capability) -> bool:  # noqa: ANN001
    async with factory() as session:
        return await holds_capability(session, company, holder, project, capability)


async def _setting(factory):  # noqa: ANN001, ANN202
    """A company, a member granted on one of two projects, and another member who makes the cards."""
    company = await _company(factory)
    holder, author = await seed_person(factory, company), await seed_person(factory, company)
    inside, outside = await seed_project(factory, company), await seed_project(factory, company)
    await _grant(factory, company, inside, holder)
    return company, holder, author, inside, outside


@pytest.mark.asyncio
async def test_no_project_is_outside_every_grant(session_factory):  # noqa: F811
    company, holder, author, inside, _ = await _setting(session_factory)
    loose = await seed_card(session_factory, company, author)

    assert await _holds(session_factory, company, holder, None, "contact.write") is False
    assert await patch_card(session_factory, company, loose, holder) == 403


@pytest.mark.asyncio
async def test_a_grant_reaches_only_its_project(session_factory):  # noqa: F811
    company, holder, author, inside, outside = await _setting(session_factory)
    within = await seed_card(session_factory, company, author, inside)
    beyond = await seed_card(session_factory, company, author, outside)

    assert await patch_card(session_factory, company, within, holder) == 200
    assert await patch_card(session_factory, company, beyond, holder) == 403


@pytest.mark.asyncio
async def test_a_card_with_no_creator_stays_with_admins_under_a_grant(session_factory):  # noqa: F811
    company, holder, _, inside, _ = await _setting(session_factory)
    old = await seed_card(session_factory, company, None, inside)

    assert await patch_card(session_factory, company, old, holder) == 403


@pytest.mark.asyncio
async def test_a_grant_holder_files_new_cards_into_the_project_only(session_factory):  # noqa: F811
    company, holder, author, inside, outside = await _setting(session_factory)
    url = f"/api/llc/contacts/{company}"
    async with session_factory() as session:
        session.add(
            Organization(
                id=company,
                name="Acme",
                slug=f"acme-{company.hex[:8]}",
                settings={},
                llc_status="active",
                issue_counter=0,
                budget_monthly_cents=0,
                spent_monthly_cents=0,
            )
        )
        await session.commit()

    async with client_for(session_factory, company, holder.id) as client:
        made = await client.post(url, json={"full_name": "Ada", "project_id": str(inside)})
        other = await client.post(url, json={"full_name": "Bo", "project_id": str(outside)})
        unknown = await client.post(url, json={"full_name": "Cy", "project_id": str(uuid.uuid4())})
    async with client_for(session_factory, company, author.id) as client:
        ungranted = await client.post(url, json={"full_name": "Di", "project_id": str(inside)})

    assert (made.status_code, other.status_code, unknown.status_code, ungranted.status_code) == (201, 403, 404, 403)
    assert (made.json()["project_id"], made.json()["can_edit"]) == (str(inside), True)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["revoked", "completed"])
async def test_a_grant_lapses(session_factory, ending: str):  # noqa: F811
    company, holder, _, inside, _ = await _setting(session_factory)
    assert await _holds(session_factory, company, holder, inside, "contact.write") is True
    async with session_factory() as session:
        if ending == "completed":
            (await session.get(LLCProject, inside)).status = "completed"
        else:
            (grant,) = await ProjectGrantService().list_active(session, company, inside)
            await ProjectGrantService().revoke(session, company, inside, grant.id, actor_user_id=ADMIN)
        await session.commit()

    assert await _holds(session_factory, company, holder, inside, "contact.write") is False


@pytest.mark.asyncio
async def test_issuing_needs_an_owner_or_admin_and_a_grantable_capability(session_factory):  # noqa: F811
    company = await _company(session_factory)
    member = await seed_person(session_factory, company)
    project = await seed_project(session_factory, company)
    url = f"/api/llc/projects/{project}/grants"
    body = {"holder": {"type": "user", "id": str(member.id)}, "capability": "contact.write"}

    async with client_for(session_factory, company, member.id) as client:
        refused = await client.post(url, json=body)
    async with client_for(session_factory, company, ADMIN) as client:
        invented = [
            (await client.post(url, json={**body, "capability": name})).status_code
            for name in ("admin.reporting_line.write", "work_item.write")
        ]
        assert await _all(session_factory, LLCProjectGrant) == []
        issued = await client.post(url, json=body)
        again = await client.post(url, json=body)
        removed = await client.delete(f"{url}/{issued.json()['id']}")

    assert (refused.status_code, invented) == (403, [422, 422])
    assert (issued.status_code, again.json()["id"], removed.status_code) == (201, issued.json()["id"], 204)


@pytest.mark.asyncio
async def test_one_resolution_answers_for_contacts_and_work_items(session_factory):  # noqa: F811
    company, holder, author, inside, _ = await _setting(session_factory)
    card = await seed_card(session_factory, company, author, inside)
    item = uuid.uuid4()
    async with session_factory() as session:
        session.add(
            LLCWorkItem(
                id=item, company_id=company, project_id=inside, identifier="P-1", title="T", type="task", labels=[]
            )
        )
        await session.commit()

    async with session_factory() as session:
        found = [
            await project_of(session, company, kind, key) for kind, key in (("contact", card), ("work_item", item))
        ]
        unknown = await project_of(session, company, "sprint", item)
        elsewhere = await project_of(session, uuid.uuid4(), "work_item", item)

    assert (found, unknown, elsewhere) == ([inside, inside], None, None)


@pytest.mark.asyncio
async def test_the_project_manager_reads_tasks_by_capability_not_by_line(session_factory):  # noqa: F811
    company = await _company(session_factory)
    manager, member, boss = [await seed_person(session_factory, company) for _ in range(3)]
    await _set_line(session_factory, company, member, boss)
    project, other = await seed_project(session_factory, company), await seed_project(session_factory, company)
    await _team(session_factory, company, project, manager=manager, members=[member])

    held = [
        await _holds(session_factory, company, who, where, MANAGER_READ_CAPABILITY)
        for who, where in ((manager, project), (manager, other), (boss, project))
    ]

    assert held == [True, False, False]


@pytest.mark.asyncio
async def test_a_grant_holder_holds_nothing_company_wide(session_factory):  # noqa: F811
    company, holder, author, _, _ = await _setting(session_factory)
    admin_only = [p for p in Permission if p.name.startswith("ADMIN_")]

    assert admin_only and not {p.value for p in Permission} & (GRANTABLE_CAPABILITIES | {MANAGER_READ_CAPABILITY})
    assert not [p.value for p in admin_only if role_has_permission("user", p.value)]
    async with session_factory() as session:
        with pytest.raises(NotAuthorisedError):
            await ReportingLineService().set_line(
                session, company_id=company, subject=author, manager=holder, actor_user_id=holder.id
            )


@pytest.mark.asyncio
async def test_removing_a_member_ends_their_grants_and_rejoining_restores_none(session_factory):  # noqa: F811
    company, holder, _author, inside, _ = await _setting(session_factory)
    service = MembershipService()
    async with session_factory() as session:
        await service.remove_member(session, str(company), str(holder.id), actor_id=str(ADMIN))
        await service.add_member(session, str(company), str(holder.id), actor_id=str(ADMIN))
        await session.commit()
        assert await ProjectGrantService().list_active(session, company, inside) == []

    assert await _holds(session_factory, company, holder, inside, "contact.write") is False


@pytest.mark.asyncio
async def test_a_platform_admin_files_into_a_project_of_the_path_company(session_factory):  # noqa: F811
    company, _holder, _author, inside, _ = await _setting(session_factory)
    elsewhere = await seed_project(session_factory, await _company(session_factory))
    admin = uuid.uuid4()

    async with client_for(session_factory, company, admin) as client:
        app = client._transport.app  # type: ignore[attr-defined]
        app.dependency_overrides[require_org_context] = lambda: TenantContext(
            org_id=uuid.uuid4(), user_id=admin, is_platform_admin=True
        )
        codes = [
            (
                await client.post(
                    f"/api/llc/contacts/{company}", json={"full_name": "Filed", "project_id": str(project)}
                )
            ).status_code
            for project in (inside, elsewhere)
        ]

    assert codes == [201, 404]
