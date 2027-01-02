# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pause, resume and terminate record the verified principal id (#21136)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import heartbeat
from api.heartbeat_scope import AgentScope
from api.schemas_heartbeat import AgentPauseRequest, AgentResumeRequest, AgentTerminateRequest
from models.heartbeat import HeartbeatStatus
from services.audit import audit as audit_store
from services.audit.taxonomy import AuditAction, action_name

CALLER = {"id": "principal-7", "username": "alice", "role": "admin"}
SCOPE = AgentScope(company_id=None, platform_admin=True)


def _state(status, paused_by=None):
    return SimpleNamespace(
        agent_id="a1",
        status=status.value,
        paused_by=paused_by,
        pre_pause_status=None,
        control_id=None,  # the row's last control (#21376); every control reads it to restore only its own change
        paused_reason=None,
        paused_at=None,
        heartbeat_interval_seconds=60,
    )


@pytest.fixture
def harness(monkeypatch):
    audits = []

    async def _record(event):
        audits.append({"user_id": event.actor_id, "action": event.action, "resource_id": event.resource_id})
        return True

    monkeypatch.setattr(audit_store, "record_committed", _record)
    monkeypatch.setattr(heartbeat, "_state_to_response", lambda state, *a: state)
    session = MagicMock(commit=AsyncMock(), refresh=AsyncMock())
    monkeypatch.setattr(heartbeat, "_paused_by_name", AsyncMock(return_value=None))
    scheduler = MagicMock(disable_agent=AsyncMock(), enable_agent=AsyncMock())

    def install(state):
        monkeypatch.setattr(heartbeat, "_get_or_create_state", AsyncMock(return_value=state))

    return audits, session, scheduler, install


@pytest.mark.asyncio
async def test_pause_records_principal_and_ignores_forged_body_actor(harness):
    audits, session, scheduler, install = harness
    state = _state(HeartbeatStatus.ACTIVE)
    install(state)
    body = AgentPauseRequest(reason="r", paused_by="system:forged")
    await heartbeat.pause_agent("a1", body, session, scheduler, SCOPE, CALLER)
    assert state.paused_by == "principal-7"
    assert audits[0]["user_id"] == "principal-7"
    assert audits[0]["action"] == action_name(AuditAction.AGENT_PAUSE)
    assert audits[0]["resource_id"] == "a1"


@pytest.mark.asyncio
async def test_resume_emits_audit_event_naming_caller(harness):
    audits, session, scheduler, install = harness
    install(_state(HeartbeatStatus.PAUSED, paused_by="principal-1"))
    await heartbeat.resume_agent("a1", AgentResumeRequest(), session, scheduler, SCOPE, CALLER)
    assert audits[0]["user_id"] == "principal-7"
    assert audits[0]["action"] == action_name(AuditAction.AGENT_RESUME)


@pytest.mark.asyncio
async def test_terminate_stores_principal_id_not_username(harness):
    audits, session, scheduler, install = harness
    state = _state(HeartbeatStatus.ACTIVE)
    install(state)
    await heartbeat.terminate_agent("a1", AgentTerminateRequest(reason="r"), session, scheduler, SCOPE, CALLER)
    assert state.paused_by == "principal-7"
    assert audits[0]["action"] == action_name(AuditAction.AGENT_TERMINATE)


def test_actor_is_an_admitted_service_name_and_refuses_a_bare_username_21368():
    """#21368: no ``or "unknown"`` / username fallback; a service is named, an identity-less caller is a 401."""
    assert heartbeat._actor_id({"username": "service:slm", "service": True}) == "service:slm"
    for bare in ({"username": "svc"}, {"username": "dev-user", "role": "admin"}):
        with pytest.raises(HTTPException) as refused:
            heartbeat._actor_id(bare)
        assert refused.value.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["pause", "resume", "terminate"])
async def test_a_caller_with_no_principal_is_refused_and_nothing_is_stored_21368(harness, route):
    audits, session, scheduler, install = harness
    state = _state(HeartbeatStatus.PAUSED if route == "resume" else HeartbeatStatus.ACTIVE, paused_by="principal-1")
    before = dict(vars(state))
    install(state)
    bodies = {"pause": AgentPauseRequest(), "resume": AgentResumeRequest(), "terminate": AgentTerminateRequest()}
    with pytest.raises(HTTPException) as refused:
        await getattr(heartbeat, f"{route}_agent")("a1", bodies[route], session, scheduler, SCOPE, {"username": "x"})
    assert refused.value.status_code == 401
    assert vars(state) == before
    assert audits == []


@pytest.mark.asyncio
async def test_an_admitted_service_pauses_under_its_service_name_21368(harness):
    audits, session, scheduler, install = harness
    state = _state(HeartbeatStatus.ACTIVE)
    install(state)
    svc = {"username": "service:slm", "role": "service", "service": True}
    await heartbeat.pause_agent("a1", AgentPauseRequest(reason="r"), session, scheduler, SCOPE, svc)
    assert state.paused_by == "service:slm"
    assert audits[0]["user_id"] == "service:slm"


@pytest.mark.asyncio
async def test_event_is_written_before_the_commit(harness):
    audits, session, scheduler, install = harness
    install(_state(HeartbeatStatus.ACTIVE))
    session.commit.side_effect = lambda: audits.append("commit")
    await heartbeat.pause_agent("a1", AgentPauseRequest(reason="r"), session, scheduler, SCOPE, CALLER)
    assert audits[0]["action"] == action_name(AuditAction.AGENT_PAUSE)
    assert audits[1] == "commit"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["pause", "resume", "terminate"])
async def test_failed_audit_write_is_503_and_changes_nothing(harness, monkeypatch, route):
    audits, session, scheduler, install = harness
    monkeypatch.setattr(audit_store, "record_committed", AsyncMock(return_value=False))
    paused = HeartbeatStatus.PAUSED if route == "resume" else HeartbeatStatus.ACTIVE
    state = _state(paused, paused_by="principal-1")
    before = dict(vars(state))
    install(state)
    bodies = {"pause": AgentPauseRequest(), "resume": AgentResumeRequest(), "terminate": AgentTerminateRequest()}
    handler = getattr(heartbeat, f"{route}_agent")
    with pytest.raises(HTTPException) as exc:
        await handler("a1", bodies[route], session, scheduler, SCOPE, CALLER)
    assert exc.value.status_code == 503
    assert exc.value.detail == "Audit trail unavailable; nothing was changed"
    assert vars(state) == before
    session.commit.assert_not_called()
    scheduler.disable_agent.assert_not_called()
    scheduler.enable_agent.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", [None, "system:budget", "alice-legacy"])
async def test_paused_by_name_is_none_without_a_user_id(actor):
    session = MagicMock(execute=AsyncMock())
    assert await heartbeat._paused_by_name(session, actor) is None
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_paused_by_name_resolves_through_the_shared_helper(monkeypatch):
    helper = AsyncMock(return_value="Alice A")
    monkeypatch.setattr(heartbeat, "display_name_of", helper)
    uid = "11111111-1111-1111-1111-111111111111"
    assert await heartbeat._paused_by_name(MagicMock(), uid) == "Alice A"
    helper.assert_awaited_once()
