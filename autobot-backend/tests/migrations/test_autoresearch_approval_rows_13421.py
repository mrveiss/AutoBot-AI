# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Autoresearch approvals in the one record, against a real migrated schema (#13421)."""

import asyncio
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import api.approval_gates as gate_routes
import api.autoresearch_approvals as research_routes
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.eventually import eventually
from autobot_shared.time_utils import now_utc
from models.approval import Approval
from services import approval_wait
from services.approval_gate_service import ApprovalGateService
from services.autoresearch import approval_gate, approval_records
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

_ADMIN = {"username": "root", "role": "admin", "auth_method": "session"}
_PLAIN = {"username": "alice", "role": "user", "auth_method": "session"}
_POLL = 0.05


async def _none():
    return None


@pytest.fixture
async def env(fresh_db_url, monkeypatch):
    """A migrated database behind the gate, the waiter and both routers; ``who`` is the signed-in user."""
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    monkeypatch.setattr(ApprovalGateService, "_notify", lambda self, e, a: _none())
    for module in (approval_gate, approval_wait):
        monkeypatch.setattr(module, "get_async_session_factory", lambda: maker)
    who = dict(_ADMIN)

    async def _db():
        async with maker() as session:
            yield session

    app = FastAPI()
    app.include_router(gate_routes.router)
    app.include_router(research_routes.router, prefix="/autoresearch")
    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_current_user] = lambda: who
    app.dependency_overrides[check_admin_permission] = lambda: True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client, maker, who
    await engine.dispose()


async def _file(owner=None, wait=60.0, experiment="e1"):
    return await approval_gate.ApprovalGate().request_approval(
        "s1", experiment, {"topic": "t"}, wait_seconds=wait, owner_user=owner
    )


async def _row(maker, approval_id):
    async with maker() as session:
        return await ApprovalGateService(session).get(approval_id)


async def _backdate(maker, approval_id):
    async with maker() as session:
        past = now_utc() - timedelta(seconds=5)
        await session.execute(update(Approval).where(Approval.id == approval_id).values(expires_at=past))
        await session.commit()


@pytest.mark.parametrize("verb,answer", [("approve", "approved"), ("reject", "rejected")])
async def test_a_decision_through_the_gate_route_ends_the_wait_and_names_the_decider(env, verb, answer):
    client, maker, _ = env
    row = await _file()
    waiter = asyncio.create_task(approval_gate.ApprovalGate().wait_for_approval(row, _POLL))

    resp = await client.post(f"/approval-gates/{row.id}/{verb}", json={})

    assert resp.status_code == 200, resp.text
    assert await asyncio.wait_for(waiter, timeout=30) == answer
    assert (await _row(maker, row.id)).decided_by_user == "root"


async def test_at_the_deadline_the_row_is_expired_and_a_later_approve_is_refused(env):
    client, maker, _ = env
    row = await _file(wait=1.0)

    assert await approval_gate.ApprovalGate().wait_for_approval(row, _POLL) == "timeout"

    assert (await _row(maker, row.id)).status == "expired"
    assert (await client.post(f"/approval-gates/{row.id}/approve", json={})).status_code == 400


async def test_a_row_whose_run_is_gone_cannot_be_approved_past_its_expiry(env):
    """A restart during the wait: nothing polls, the row still expires."""
    client, maker, _ = env
    row = await _file()
    await _backdate(maker, row.id)

    assert (await client.get("/approval-gates/pending?source=autoresearch")).json() == []
    assert (await client.post(f"/approval-gates/{row.id}/approve", json={})).status_code == 400
    assert (await _row(maker, row.id)).status == "expired"


async def test_a_non_admin_named_as_owner_gets_404_and_sees_nothing(env):
    client, maker, who = env
    row = await _file(owner="alice")
    who.update(_PLAIN)

    assert (await client.get("/approval-gates/pending")).json() == []
    assert (await client.get("/approval-gates")).json() == []
    assert (await client.get(f"/approval-gates/{row.id}")).status_code == 404
    assert (await client.post(f"/approval-gates/{row.id}/approve", json={})).status_code == 404
    assert (await _row(maker, row.id)).status == "pending"

    who.update(_ADMIN)
    assert [r["id"] for r in (await client.get("/approval-gates/pending")).json()] == [str(row.id)]


async def test_two_decisions_at_once_have_one_winner_and_the_waiter_sees_it(env):
    client, maker, _ = env
    row = await _file()
    waiter = asyncio.create_task(approval_gate.ApprovalGate().wait_for_approval(row, _POLL))

    approve, reject = await asyncio.gather(
        client.post(f"/approval-gates/{row.id}/approve", json={}),
        client.post(f"/approval-gates/{row.id}/reject", json={}),
    )

    assert sorted([approve.status_code, reject.status_code]) == [200, 400]
    stored = (await _row(maker, row.id)).status
    await eventually(waiter.done, watch=None)
    assert waiter.result() == stored


async def test_the_old_addresses_answer_from_the_row_and_move_it(env):
    client, maker, _ = env
    row = await _file()

    listed = (await client.get("/autoresearch/approvals/pending")).json()["approvals"]
    assert [(a["session_id"], a["experiment_id"], a["status"], a["details"]) for a in listed] == [
        ("s1", "e1", "pending", {"topic": "t"})
    ]
    resp = await client.post("/autoresearch/approvals/s1/e1", json={"decision": "approved"})

    assert resp.json() == {"session_id": "s1", "experiment_id": "e1", "decision": "approved"}
    stored = await _row(maker, row.id)
    assert (stored.status, stored.decided_by_user) == ("approved", "root")
    assert (await client.get("/autoresearch/approvals/pending")).json() == {"approvals": []}
    again = await client.post("/autoresearch/approvals/s1/e1", json={"decision": "rejected"})
    assert again.status_code == 404


async def test_a_request_beyond_the_listed_page_can_still_be_decided(env, monkeypatch):
    client, maker, _ = env
    monkeypatch.setattr(approval_records, "_PAGE_LIMIT", 1)
    older = await _file(experiment="e1")
    await _file(experiment="e2")

    resp = await client.post("/autoresearch/approvals/s1/e1", json={"decision": "approved"})

    assert resp.status_code == 200, resp.text
    assert (await _row(maker, older.id)).status == "approved"


async def test_the_old_decide_address_needs_a_person(env):
    client, maker, who = env
    row = await _file()
    who.update({"auth_method": "run_jwt", "username": "run:abc"})

    resp = await client.post("/autoresearch/approvals/s1/e1", json={"decision": "approved"})

    assert resp.status_code == 403
    assert (await _row(maker, row.id)).status == "pending"
