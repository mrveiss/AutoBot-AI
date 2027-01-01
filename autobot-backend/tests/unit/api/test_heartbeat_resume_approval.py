# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Resume of a system-paused agent waits for an admin approval (GH#8734).

The resume route, the approval request helper and ``GovernanceEngine`` are the
real ones. The skills database, Redis, the audit store and the scheduler are
stand-ins.
"""

from __future__ import annotations

import importlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import heartbeat
from api.heartbeat_scope import AgentScope
from api.schemas_heartbeat import AgentResumeRequest
from models.heartbeat import HeartbeatStatus
from services.audit import audit as audit_store
from skills import db as skills_db
from skills import governance
from tests.helpers._audit_double import AuditDouble

SCOPE = AgentScope(company_id=None, platform_admin=True)


def _user(role: str | None = "user") -> dict:
    claims = {"id": "principal-7", "username": "alice"}
    return claims if role is None else {**claims, "role": role}


@pytest.fixture
def harness(monkeypatch):
    audit = AuditDouble()
    monkeypatch.setattr(audit_store, "record_committed", audit.record)
    monkeypatch.setattr(heartbeat, "_state_to_response", lambda state, *a: state)
    monkeypatch.setattr(heartbeat, "_paused_by_name", AsyncMock(return_value=None))
    get_state = AsyncMock()
    monkeypatch.setattr(heartbeat, "_get_or_create_state", get_state)

    approval_db = MagicMock()

    @asynccontextmanager
    async def _skills_session():
        yield approval_db

    monkeypatch.setattr(skills_db, "skills_session_context", _skills_session)
    redis = MagicMock(publish=AsyncMock())
    redis_module = importlib.import_module("autobot_shared.redis_client")
    monkeypatch.setattr(redis_module, "get_async_redis_client", AsyncMock(return_value=redis))

    session = MagicMock(commit=AsyncMock(), refresh=AsyncMock(), rollback=AsyncMock())
    scheduler = MagicMock(enable_agent=AsyncMock())

    def paused(paused_by, agent_id="a1"):
        get_state.return_value = SimpleNamespace(
            agent_id=agent_id,
            status=HeartbeatStatus.PAUSED.value,
            paused_by=paused_by,
            paused_reason="why",
            paused_at="then",
            control_id="earlier-control",
            heartbeat_interval_seconds=60,
        )
        return get_state.return_value

    async def resume(user, agent_id="a1"):
        return await heartbeat.resume_agent(agent_id, AgentResumeRequest(), session, scheduler, SCOPE, user)

    return SimpleNamespace(
        audit=audit, approval_db=approval_db, redis=redis, scheduler=scheduler, paused=paused, resume=resume
    )


def _recorded(harness) -> list:
    return [call.args[0] for call in harness.approval_db.add.call_args_list]


def _assert_not_resumed(harness, state, before: dict) -> None:
    assert vars(state) == before
    harness.scheduler.enable_agent.assert_not_called()
    assert harness.audit.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "viewer", "", None])
async def test_a_non_admin_gets_202_and_the_agent_stays_paused(harness, role):
    state = harness.paused("system:budget")
    before = dict(vars(state))

    response = await harness.resume(_user(role))

    assert response.status_code == 202
    body = json.loads(response.body)
    (approval,) = _recorded(harness)
    assert body["approval_id"] == approval.id != ""
    assert body["status"] == "pending"
    _assert_not_resumed(harness, state, before)


@pytest.mark.asyncio
async def test_the_approval_names_the_agent_the_requester_and_the_pause_source(harness):
    harness.paused("system:error", agent_id="agent-42")

    await harness.resume(_user(), agent_id="agent-42")

    (approval,) = _recorded(harness)
    assert approval.skill_id == "agent:resume:agent-42"
    assert approval.requested_by == "alice"
    assert approval.reason == "resume agent agent-42 (auto-paused by system:error)"
    assert approval.status == "pending"
    channel, message = harness.redis.publish.await_args.args
    assert channel == governance.REDIS_APPROVAL_CHANNEL
    assert json.loads(message)["approval_id"] == approval.id


@pytest.mark.asyncio
async def test_each_agent_gets_its_own_approval(harness):
    for agent_id in ("agent-A", "agent-B"):
        harness.paused("system:budget", agent_id=agent_id)
        await harness.resume(_user(), agent_id=agent_id)

    first, second = _recorded(harness)
    assert (first.skill_id, second.skill_id) == ("agent:resume:agent-A", "agent:resume:agent-B")
    assert first.id != second.id


@pytest.mark.asyncio
async def test_a_user_object_without_a_dict_is_gated_the_same_way(harness):
    state = harness.paused("system:budget")
    before = dict(vars(state))

    response = await harness.resume(SimpleNamespace(role="user", username="eve"))

    assert response.status_code == 202
    assert _recorded(harness)[0].requested_by == "eve"
    _assert_not_resumed(harness, state, before)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "superadmin", "Admin"])
async def test_an_admin_resumes_a_system_paused_agent_at_once(harness, role):
    state = harness.paused("system:budget")

    await harness.resume(_user(role))

    assert state.status == HeartbeatStatus.ACTIVE.value
    harness.scheduler.enable_agent.assert_awaited_once_with("a1", 60)
    assert _recorded(harness) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("paused_by", ["principal-1", "user", "user:alice", "", None])
async def test_a_pause_that_is_not_the_systems_needs_no_approval(harness, paused_by):
    state = harness.paused(paused_by)

    await harness.resume(_user())

    assert state.status == HeartbeatStatus.ACTIVE.value
    harness.scheduler.enable_agent.assert_awaited_once_with("a1", 60)
    assert _recorded(harness) == []


@pytest.mark.asyncio
async def test_nothing_resumes_when_the_approval_cannot_be_recorded(harness):
    harness.approval_db.add.side_effect = ConnectionError("db down")
    state = harness.paused("system:budget")
    before = dict(vars(state))

    await harness.resume(_user())

    _assert_not_resumed(harness, state, before)


@pytest.mark.asyncio
async def test_a_failed_notification_keeps_the_record_and_the_pause(harness):
    harness.redis.publish.side_effect = ConnectionError("redis down")
    state = harness.paused("system:budget")
    before = dict(vars(state))

    response = await harness.resume(_user())

    assert response.status_code == 202
    assert len(_recorded(harness)) == 1
    _assert_not_resumed(harness, state, before)


@pytest.mark.asyncio
async def test_nothing_resumes_when_the_approval_request_raises(harness, monkeypatch):
    refused = AsyncMock(side_effect=RuntimeError("governance down"))
    monkeypatch.setattr(governance.GovernanceEngine, "request_activation", refused)
    state = harness.paused("system:budget")
    before = dict(vars(state))

    with pytest.raises(HTTPException) as failed:
        await harness.resume(_user())

    assert failed.value.status_code == 500
    _assert_not_resumed(harness, state, before)
