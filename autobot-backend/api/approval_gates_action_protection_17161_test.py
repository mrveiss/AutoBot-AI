# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may create, see and decide five post-approval actions, through the routes (#17161, #20046)."""

import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.compiler import compiles

import api.approval_gates as route
from api.user_management.dependencies import get_db_session
from auth_middleware import get_current_user
from models.approval import Approval, ApprovalComment, TaskApprovalLink
from services import approval_execution
from services.approval_gate_service import ApprovalGateService
from services.install_cleanup_actions import ENV_COPIES_ACTION, register_install_cleanup_actions
from services.knowledge.collection_space_stamp_action import register_stamp_action
from services.legacy_transcript_disposal_action import register_disposal_action
from services.oauth_bundle_strip_action import register_strip_action
from services.orphan_storage_cleanup_action import register_cleanup_action

_PERSON = {
    "username": "pat",
    "role": "user",
    "user_id": "00000000-0000-4000-8000-000000000001",
    "auth_method": "session",
}
_ADMIN = {
    "username": "root",
    "role": "admin",
    "user_id": "00000000-0000-4000-8000-000000000002",
    "auth_method": "session",
}
_ORPHAN = {"action": "orphan_storage_delete", "provider": "code_source_clone", "candidate_id": "abc"}
_OAUTH = {"action": "oauth_bundle_strip_app_credentials", "backup_reference": "b"}
_ADMINS = "services.approval_four_eyes.lock_active_platform_admin_ids"
_ADMIN_DECIDES = [_ORPHAN, _OAUTH, {"action": ENV_COPIES_ACTION, "node": "n"}]


@compiles(JSONB, "sqlite")
def _jsonb_as_json(element, compiler, **kw):
    return "JSON"


@pytest.fixture
def executed(monkeypatch) -> AsyncMock:
    """The five real registrations in an emptied registry; the returned mock stands in for the deletion."""
    for name, empty in (
        ("_REGISTRY", {}),
        ("_PROPOSERS", {}),
        ("_SERVER_ONLY", set()),
        ("_ADMIN_ONLY", set()),
        ("_DECISION_REVIEWS", {}),
    ):
        monkeypatch.setattr(approval_execution, name, empty)
    register_stamp_action()
    register_disposal_action()
    register_strip_action()
    register_cleanup_action()
    register_install_cleanup_actions()
    handler = AsyncMock()
    for context in _ADMIN_DECIDES:
        monkeypatch.setitem(approval_execution._REGISTRY, context["action"], handler)
    monkeypatch.setattr(approval_execution, "_publish_completion", AsyncMock())
    monkeypatch.setattr(ApprovalGateService, "_notify", AsyncMock())
    monkeypatch.setattr(route, "requester_names", AsyncMock(return_value={}))
    monkeypatch.setattr("api.approval_gates_approver.audit_log", AsyncMock(return_value=True))
    monkeypatch.setattr(_ADMINS, AsyncMock(return_value={uuid.UUID(_ADMIN["user_id"])}))  # one administrator
    return handler


@pytest.fixture
async def world(executed):
    """An HTTP client on the real router and a real database; ``world.user`` is who is signed in."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    async with engine.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)

    async def _session():
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session

    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_db_session] = _session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        app.dependency_overrides[get_current_user] = lambda: client.user
        client.user = _PERSON
        client.engine = engine
        yield client
    await engine.dispose()


async def _create(world, user, context):
    world.user = user
    body = {"title": f"remove {uuid.uuid4()}", "approval_type": "destructive_action", "context": context}
    return await world.post("/approval-gates", json=body)


async def _waiting(world, context) -> str:
    """A pending request, filed the way production files it; returns its id."""
    if context is _ORPHAN:  # the Data hygiene page's call
        created = await _create(world, _ADMIN, context)
        assert created.status_code == 201, created.text
        return created.json()["id"]
    async with AsyncSession(world.engine, expire_on_commit=False) as session:  # a server-side proposer
        approval = await ApprovalGateService(session).create_approval(
            title="t", approval_type="destructive_action", context=context, requested_by_agent=_ADMIN["user_id"]
        )
    return str(approval.id)


async def _listed(world, user, path):
    world.user = user
    response = await world.get(path)
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "context",
    [
        {"action": "stamp_collection_embedding_space", "collection": "c", "model": "m", "dim": 8},
        {"action": "legacy_transcript_delete", "session_id": str(uuid.UUID(int=7))},
        _OAUTH,
    ],
    ids=lambda context: context["action"],
)
async def test_an_ordinary_person_cannot_create_a_request_only_the_server_files(world, context):
    response = await _create(world, _PERSON, context)

    assert response.status_code == 403, response.text
    assert "only by the server" in response.json()["detail"]
    assert await _listed(world, _ADMIN, "/approval-gates") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("context", _ADMIN_DECIDES, ids=lambda context: context["action"])
async def test_an_ordinary_person_cannot_see_or_decide_it(world, executed, context):
    approval_id = await _waiting(world, context)

    for path in ("/approval-gates", "/approval-gates/pending"):
        assert await _listed(world, _PERSON, path) == []
    world.user = _PERSON
    assert (await world.get(f"/approval-gates/{approval_id}")).status_code == 404
    for verb in ("approve", "reject"):
        assert (await world.post(f"/approval-gates/{approval_id}/{verb}", json={})).status_code == 404
    executed.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("context", _ADMIN_DECIDES, ids=lambda context: context["action"])
async def test_an_administrator_sees_and_approves_it(world, executed, context):
    approval_id = await _waiting(world, context)

    for path in ("/approval-gates", "/approval-gates/pending"):
        assert await _listed(world, _ADMIN, path) == [approval_id]
    response = await world.post(f"/approval-gates/{approval_id}/approve", json={})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"
    executed.assert_awaited_once()


@pytest.mark.asyncio
async def test_with_two_administrators_a_self_approval_is_refused_and_stays_pending(world, executed, monkeypatch):
    other = {**_ADMIN, "username": "second", "user_id": "00000000-0000-4000-8000-000000000003"}
    both = {uuid.UUID(_ADMIN["user_id"]), uuid.UUID(other["user_id"])}
    monkeypatch.setattr(_ADMINS, AsyncMock(return_value=both))
    approval_id = await _waiting(world, _ADMIN_DECIDES[-1])  # the secrets file copies, filed by _ADMIN

    world.user = _ADMIN
    assert (await world.post(f"/approval-gates/{approval_id}/approve", json={})).status_code == 400
    assert (await world.get(f"/approval-gates/{approval_id}")).json()["status"] == "pending"
    executed.assert_not_awaited()

    world.user = other
    response = await world.post(f"/approval-gates/{approval_id}/approve", json={})
    assert response.status_code == 200, response.text
    executed.assert_awaited_once()
