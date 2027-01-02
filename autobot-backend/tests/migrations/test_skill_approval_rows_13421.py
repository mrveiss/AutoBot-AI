# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Skill approvals in the one record, against a real migrated schema and a real skills store (#13421).

The refusals are judged with the real ``auth_middleware``: each test overrides exactly the dependencies
the two router modules bound with the real functions, and controls only the identity they read.
"""

import asyncio
import uuid
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import api.approval_gates as gate_routes
import api.skills_governance as skill_routes
import skills.db as skills_db
from api.user_management.dependencies import get_db_session
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from skills import approval_rows
from skills.governance import GovernanceEngine
from skills.hub import SkillHub
from skills.models import GovernanceMode, SkillApproval, SkillPackage, SkillsBase, SkillState
from tests.conftest import load_real_auth_middleware
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

#: An administrator as the SLM's token resolves: a named person whose token carries no login marker.
_SLM_ADMIN = {"username": "slm-root", "role": "admin", "auth_method": "jwt", "login_token": False}
_PLAIN = {"username": "alice", "role": "user", "auth_method": "jwt", "login_token": True}
_REAL_NOTIFY = ApprovalGateService._notify
_BASE = "/skills/governance"


@pytest.fixture
async def env(fresh_db_url, tmp_path, monkeypatch):
    """A migrated database, a skills SQLite file and both routers; ``who`` is the signed-in user."""
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    store = skills_db._SkillsEngineManager()
    store._engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'skills.db'}")
    async with store.get().begin() as conn:
        await conn.run_sync(SkillsBase.metadata.create_all)
    monkeypatch.setattr(skills_db, "_manager", store)
    monkeypatch.setattr(approval_rows, "get_async_session_factory", lambda: maker)
    monkeypatch.setattr(ApprovalGateService, "_notify", AsyncMock())
    who = dict(_SLM_ADMIN)
    async with _client(maker, who, monkeypatch) as client:
        yield client, maker, who, tmp_path / "skills.db"
    await store.close()
    await engine.dispose()


def _client(maker, who, monkeypatch) -> httpx.AsyncClient:
    real = load_real_auth_middleware()

    async def _no_token(_request):
        return None

    class _Middleware:
        get_user_from_request = staticmethod(lambda _request: dict(who) or None)
        _extract_user_from_run_jwt = staticmethod(_no_token)
        _extract_user_from_device_jwt = staticmethod(_no_token)

    async def _db():
        async with maker() as session:
            yield session

    monkeypatch.setattr(real, "get_auth_middleware", lambda: _Middleware())
    app = FastAPI()
    app.include_router(skill_routes.router, prefix=_BASE)
    app.include_router(gate_routes.router)
    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[skill_routes.get_current_user] = real.get_current_user
    app.dependency_overrides[gate_routes.get_current_user] = real.get_current_user
    app.dependency_overrides[skill_routes.check_admin_permission] = real.check_admin_permission
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _request(skill_id="skill-1", reason="needs it") -> str:
    result = await GovernanceEngine(mode=GovernanceMode.SEMI_AUTO).request_activation(
        "demo", "autobot-self", reason, skill_id=skill_id
    )
    return result.approval_id


async def _rows(maker) -> list:
    async with maker() as session:
        return list((await session.execute(select(Approval))).scalars().all())


async def _older_row(skill_id="skill-old", state="pending", requested_by="autobot-self") -> str:
    row = SkillApproval(id=str(uuid.uuid4()), skill_id=skill_id, requested_by=requested_by, reason="r", status=state)
    async with skills_db.skills_session_context() as session:
        session.add(row)
    return row.id


async def _draft(skill_id: str) -> None:
    async with skills_db.skills_session_context() as session:
        session.add(SkillPackage(id=skill_id, name=skill_id, skill_md="# demo", state=SkillState.DRAFT))


def _decide(client, approval_id: str, approved: bool):
    return client.post(f"{_BASE}/approvals/{approval_id}", json={"approved": approved})


async def test_a_request_is_one_pending_high_risk_row_with_its_reason_masked(env):
    _, maker, _, _ = env
    secret = "x" * 24  # pragma: allowlist secret

    approval_id = await _request(reason=f"password={secret}")  # pragma: allowlist secret

    (row,) = await _rows(maker)
    assert (str(row.id), row.source, row.risk_tier, row.status) == (approval_id, "skill_governance", "high", "pending")
    assert (row.owner_user, row.expires_at, row.context["skill_id"]) == (None, None, "skill-1")
    assert secret not in row.description and secret not in row.context["reason"]


async def test_the_first_decision_stands_and_names_who_took_it(env):
    client, maker, who, _ = env
    approval_id = await _request()
    assert [a["id"] for a in (await client.get(f"{_BASE}/approvals")).json()] == [approval_id]

    first = await _decide(client, approval_id, True)
    who["username"] = "another-admin"
    second = await _decide(client, approval_id, False)

    assert (first.status_code, second.status_code) == (200, 409), second.text
    (row,) = await _rows(maker)
    assert (row.status, row.decided_by_user) == ("approved", "slm-root")
    assert (await client.get(f"{_BASE}/approvals")).json() == []


async def test_a_non_admin_neither_sees_nor_decides(env):
    client, maker, who, _ = env
    approval_id = await _request()
    who.clear()
    who.update(_PLAIN)

    assert (await client.get(f"{_BASE}/approvals")).status_code == 403
    assert (await _decide(client, approval_id, True)).status_code == 403
    assert (await client.get("/approval-gates/pending")).json() == []
    assert (await client.get(f"/approval-gates/{approval_id}")).status_code == 404
    assert (await client.post(f"/approval-gates/{approval_id}/approve", json={})).status_code == 404
    who.clear()
    assert (await _decide(client, approval_id, True)).status_code == 401
    assert (await _rows(maker))[0].status == "pending"


async def test_the_skill_address_decides_no_other_sources_row(env):
    client, maker, _, _ = env
    async with maker() as session:
        other = await ApprovalGateService(session).create_approval(
            title="t", approval_type="workflow_gate", source="autoresearch", risk_tier="medium"
        )

    assert (await _decide(client, str(other.id), True)).status_code == 404
    assert (await _rows(maker))[0].status == "pending"


async def test_copying_twice_and_at_once_makes_one_row_and_leaves_the_older_one_alone(env):
    client, maker, _, store_file = env
    older_id = await _older_row()
    await _older_row("skill-done", "rejected")
    before = await asyncio.to_thread(store_file.read_bytes)

    await asyncio.gather(approval_rows.copy_pending_skill_approvals(), approval_rows.copy_pending_skill_approvals())
    assert await approval_rows.copy_pending_skill_approvals() == 0

    (row,) = await _rows(maker)
    assert (str(row.id), row.context["skill_id"], row.status) == (older_id, "skill-old", "pending")
    assert await asyncio.to_thread(store_file.read_bytes) == before
    assert (await _decide(client, older_id, True)).status_code == 200
    assert await approval_rows.copy_pending_skill_approvals() == 0
    assert [r.status for r in await _rows(maker)] == ["approved"]


async def test_a_copy_whose_older_row_was_decided_since_is_withdrawn(env):
    _, maker, _, store_file = env
    older_id = await _older_row()
    await approval_rows.copy_pending_skill_approvals()
    async with skills_db.skills_session_context() as session:
        (await session.get(SkillApproval, older_id)).status = "rejected"
    before = await asyncio.to_thread(store_file.read_bytes)

    await approval_rows.copy_pending_skill_approvals()

    assert [r.status for r in await _rows(maker)] == ["withdrawn"]
    assert await asyncio.to_thread(store_file.read_bytes) == before


async def test_two_copies_that_both_miss_the_row_still_make_one(env, monkeypatch):
    """The window between the read and the write: the database refuses the second row."""
    _, maker, _, _ = env
    await _older_row()
    await approval_rows.copy_pending_skill_approvals()
    seen = approval_rows._ids_in_record
    answers = iter([set()])

    async def _stale_first(db, ids):
        stale = next(answers, None)
        return await seen(db, ids) if stale is None else stale

    monkeypatch.setattr(approval_rows, "_ids_in_record", _stale_first)

    assert await approval_rows.copy_pending_skill_approvals() == 0
    assert len(await _rows(maker)) == 1


async def test_a_later_start_creates_nothing_for_rows_already_in_the_record(env, monkeypatch):
    await _older_row()
    await _older_row("skill-done", "approved")
    await approval_rows.copy_pending_skill_approvals()
    create = AsyncMock()
    monkeypatch.setattr(ApprovalGateService, "create_approval", create)
    withdraw = AsyncMock()
    monkeypatch.setattr(ApprovalGateService, "withdraw", withdraw)

    assert await approval_rows.copy_pending_skill_approvals() == 0

    create.assert_not_awaited()
    withdraw.assert_not_awaited()


async def _set_older(older_id: str, state: str) -> None:
    async with skills_db.skills_session_context() as session:
        (await session.get(SkillApproval, older_id)).status = state


@pytest.mark.parametrize("state", ["rejected", "approved"])
async def test_a_copy_whose_older_row_is_decided_takes_no_other_decision(env, state):
    client, maker, _, _ = env
    older_id = await _older_row()
    await approval_rows.copy_pending_skill_approvals()
    await _set_older(older_id, state)

    assert (await _decide(client, older_id, state == "rejected")).status_code == 409
    assert (await _rows(maker))[0].status == "pending"


@pytest.mark.parametrize("rejected_in", ["record", "older table"])
async def test_a_rejection_of_the_same_request_in_either_store_blocks_promotion(env, monkeypatch, rejected_in):
    client, _, _, _ = env
    promote = AsyncMock(return_value="skills/builtin/skill-1")
    monkeypatch.setattr(skill_routes.SkillPromoter, "promote", promote)
    await _draft("skill-1")
    older_id = await _older_row("skill-1")
    await approval_rows.copy_pending_skill_approvals()
    assert (await _decide(client, older_id, rejected_in == "older table")).status_code == 200
    await _set_older(older_id, "approved" if rejected_in == "record" else "rejected")

    assert (await client.post(f"{_BASE}/drafts/skill-1/promote")).status_code == 403
    promote.assert_not_awaited()


@pytest.mark.parametrize("approved_in", ["record", "older table"])
async def test_an_approved_hub_install_request_promotes_no_draft(env, monkeypatch, approved_in):
    client, maker, _, _ = env
    monkeypatch.setattr(skill_routes.SkillPromoter, "promote", AsyncMock(return_value="p"))
    community = SkillHub(hub_url="")
    monkeypatch.setattr(community, "_find_entry", AsyncMock(return_value={"id": "reg-1", "name": "demo"}))
    await _draft("demo")

    if approved_in == "record":
        with pytest.raises(PermissionError):
            await community.install("reg-1")
        (row,) = await _rows(maker)
        assert row.context["skill_id"] == "demo"
        assert (await _decide(client, str(row.id), True)).status_code == 200
    else:
        await _older_row("demo", "approved", requested_by="hub")

    assert (await client.post(f"{_BASE}/drafts/demo/promote")).status_code == 403


@pytest.mark.parametrize("approved_in", ["record", "older table"])
async def test_a_draft_is_promoted_only_once_approved(env, monkeypatch, approved_in):
    client, _, _, _ = env
    promote = AsyncMock(return_value="skills/builtin/skill-1")
    monkeypatch.setattr(skill_routes.SkillPromoter, "promote", promote)
    await _draft("skill-1")
    approval_id = await _request()

    assert (await client.post(f"{_BASE}/drafts/skill-1/promote")).status_code == 403
    if approved_in == "record":
        assert (await _decide(client, approval_id, True)).status_code == 200
    else:
        await _older_row("skill-1", "approved")

    resp = await client.post(f"{_BASE}/drafts/skill-1/promote")
    assert resp.status_code == 200, resp.text
    promote.assert_awaited_once()


async def test_the_live_event_says_only_that_a_row_moved(env, monkeypatch):
    publish = AsyncMock()
    monkeypatch.setattr(ApprovalGateService, "_notify", _REAL_NOTIFY)
    monkeypatch.setattr("events.bus.publish_event", publish)

    approval_id = await _request()

    publish.assert_awaited_once()
    assert publish.await_args.args == ("global",)
    assert publish.await_args.kwargs["payload"] == {"approval_id": approval_id, "status": "pending"}
