# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
An automatic pause asks for approval before it ends (GH#8734).

The heartbeat routes, the approval queue, its dispatcher and the resume the
approval carries out are the real ones. The database session, the audit store,
the event bus and the scheduler are stand-ins.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

from api import budget_policies, heartbeat, heartbeat_resume_request
from api.approval_gates_approver import require_action_approver_role
from api.heartbeat_scope import AgentScope
from api.schemas_heartbeat import (
    AgentErrorRequest,
    AgentPauseRequest,
    AgentRecoverRequest,
    AgentResumeRequest,
    HeartbeatConfigRequest,
)
from models.approval import Approval, ApprovalComment, ApprovalStatus
from models.heartbeat import AgentRuntimeState, HeartbeatStatus
from services import approval_action_facts, budget_policy
from services.approval_execution import ActionBlocked, is_server_only_action, set_verified_decider
from services.approval_gate_service import ApprovalGateService
from services.audit import audit as audit_store
from testkit.approval_chain import approval_chain  # noqa: F401 -- fixture
from testkit.fake_approval_session import ApprovalClaimSession, apply_update_claim
from testkit.fake_async_session import FakeResult
from tests.helpers._audit_double import AuditDouble

SCOPE = AgentScope(company_id=None, platform_admin=True)
AGENT = "agent-42"
BUDGET = "budget_policy:policy-1"
PAUSED, ACTIVE, ERROR = (s.value for s in (HeartbeatStatus.PAUSED, HeartbeatStatus.ACTIVE, HeartbeatStatus.ERROR))
OFF = HeartbeatStatus.DISABLED.value
# Fixed ids: some tests are parametrized with them, and every xdist worker has to collect the same names.
MANAGER = {"id": "00000000-0000-4000-8000-000000008731", "username": "alice", "role": "user"}
ADMIN = {"id": "00000000-0000-4000-8000-000000008732", "username": "boss", "role": "admin"}


class Harness:
    """One agent's state row and the approvals made for it, behind a session that answers from both."""

    def __init__(self) -> None:
        self.state: AgentRuntimeState | None = None
        self.session = ApprovalClaimSession(default_result=self._answer)
        self.scheduler = MagicMock(enable_agent=AsyncMock(), disable_agent=AsyncMock())
        self.audit = AuditDouble()

    def _answer(self, stmt):
        if getattr(stmt, "is_update", False):
            return apply_update_claim(self.session, stmt)
        if stmt.column_descriptions[0]["entity"] is AgentRuntimeState:
            return FakeResult([self.state] if self.state is not None else [])
        wanted = {str(value) for value in stmt.compile(dialect=postgresql.dialect()).params.values()}
        if heartbeat_resume_request.ACTION not in wanted:
            return apply_update_claim(self.session, stmt)
        return FakeResult(
            [a for a in self.approvals if {a.status, a.context["agent_id"], a.context["control_id"]} <= wanted]
        )

    @property
    def approvals(self) -> list[Approval]:
        return [o for o in self.session.added if isinstance(o, Approval)]

    @property
    def comments(self) -> list[str]:
        return [o.body for o in self.session.added if isinstance(o, ApprovalComment)]

    def agent(self, paused_by: str | None, status: str = PAUSED, control_id="new") -> AgentRuntimeState:
        self.state = AgentRuntimeState(
            id=uuid.uuid4(),
            agent_id=AGENT,
            status=status,
            paused_by=paused_by,
            paused_reason="over budget",
            control_id=uuid.uuid4() if control_id == "new" else control_id,
            heartbeat_interval_seconds=60,
        )
        return self.state

    async def call(self, route: str, user: dict | SimpleNamespace = MANAGER):
        bodies = {
            "resume": AgentResumeRequest(),
            "pause": AgentPauseRequest(reason="my own pause"),
            "recover": AgentRecoverRequest(),
        }
        handler = getattr(heartbeat, f"{route}_agent")
        return await handler(AGENT, bodies[route], self.session, self.scheduler, SCOPE, user)

    async def fail(self) -> None:
        body = AgentErrorRequest(error_detail="broken", error_code="E1")
        await heartbeat.set_agent_error(AGENT, body, self.session, self.scheduler, SCOPE)

    def budget_pause(self) -> bool:
        """What a budget's pause writes; its own session and audit are tested in ``budget_policy_pause_test``."""
        return budget_policy._write_pause(self.state, "over budget", BUDGET)

    async def budget_resume(self):
        return await budget_policies.resume_paused_agent(AGENT, True, ADMIN, self.session, self.scheduler)

    async def configure(self, enabled: bool):
        body = HeartbeatConfigRequest(heartbeat_enabled=enabled)
        return await heartbeat.update_config(AGENT, body, self.session, self.scheduler, SCOPE)

    async def decide(self, how: str = "approve", user: dict = ADMIN) -> Approval:
        """Decide the newest approval the way the approval route does."""
        decide = getattr(ApprovalGateService(self.session), how)
        known = {"decider_id": uuid.UUID(user["id"])} if how == "approve" else {}
        return await decide(self.approvals[-1].id, user["username"], None, author_type="human", **known)


@pytest.fixture
def harness(monkeypatch, approval_chain):  # noqa: F811
    made = Harness()
    monkeypatch.setattr(audit_store, "record_committed", made.audit.record)
    monkeypatch.setattr("events.bus.publish_event", AsyncMock())
    monkeypatch.setattr(heartbeat, "_state_to_response", lambda state, *a: state)
    monkeypatch.setattr(heartbeat, "_paused_by_name", AsyncMock(return_value=None))
    heartbeat_resume_request.register_resume_request_action(lambda: made.scheduler)
    return made


def _body(response) -> dict:
    assert response.status_code == 202
    return json.loads(response.body)


def _assert_still_paused(harness, paused_by: str | None, control_id) -> None:
    state = harness.state
    assert (state.status, state.paused_by, state.control_id) == (PAUSED, paused_by, control_id)
    harness.scheduler.enable_agent.assert_not_called()


# -- asking -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("paused_by", [BUDGET, "budget_policy", "system:budget", "service:slm", "", None])
async def test_a_manager_who_resumes_an_automatic_pause_queues_a_request(harness, paused_by):
    control_id = harness.agent(paused_by).control_id

    body = _body(await harness.call("resume"))

    (approval,) = harness.approvals
    assert body["approval_id"] == str(approval.id)
    assert (body["status"], bool(body["message"])) == ("pending", True)
    assert approval.status == ApprovalStatus.PENDING.value
    _assert_still_paused(harness, paused_by, control_id)
    assert harness.audit.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", "", None])
async def test_any_caller_without_the_admin_role_has_to_ask(harness, role):
    harness.agent(BUDGET)
    _body(await harness.call("resume", {**MANAGER, "role": role}))
    assert harness.state.status == PAUSED


@pytest.mark.asyncio
async def test_a_user_object_without_a_dict_is_asked_the_same_way(harness):
    harness.agent(BUDGET)
    _body(await harness.call("resume", SimpleNamespace(**MANAGER)))
    assert harness.approvals[0].requested_by_agent == f"user:{MANAGER['id']}"


@pytest.mark.asyncio
async def test_the_request_names_the_agent_its_pause_the_reason_and_who_asked(harness):
    state = harness.agent(BUDGET)

    await harness.call("resume")

    (approval,) = harness.approvals
    assert approval.context == {
        "action": heartbeat_resume_request.ACTION,
        "agent_id": AGENT,
        "control_id": str(state.control_id),
        "paused_by": BUDGET,
        "paused_reason": "over budget",
    }
    assert approval.requested_by_agent == f"user:{MANAGER['id']}"
    for said in (AGENT, BUDGET, "over budget"):
        assert said in approval.description
    assert AGENT not in approval.title  # the title is sent to every client


@pytest.mark.asyncio
async def test_asking_again_for_the_same_pause_returns_the_pending_request(harness):
    harness.agent(BUDGET)
    first, second = _body(await harness.call("resume")), _body(await harness.call("resume"))
    assert first["approval_id"] == second["approval_id"]
    assert len(harness.approvals) == 1


@pytest.mark.asyncio
async def test_a_later_pause_gets_its_own_request(harness):
    harness.agent(BUDGET)
    first = _body(await harness.call("resume"))
    harness.agent(BUDGET)  # paused again, so another control_id
    assert _body(await harness.call("resume"))["approval_id"] != first["approval_id"]


@pytest.mark.asyncio
async def test_a_pause_stored_without_a_control_id_gets_one_and_its_request_works(harness):
    harness.agent("budget_policy", control_id=None)

    first = _body(await harness.call("resume"))

    assert harness.approvals[0].context["control_id"] == str(harness.state.control_id) != "None"
    assert _body(await harness.call("resume")) == first
    await harness.decide()
    assert harness.state.status == ACTIVE


@pytest.mark.asyncio
async def test_a_request_that_cannot_be_stored_is_a_503_and_nothing_resumes(harness):
    control_id = harness.agent(BUDGET).control_id
    harness.session.commit_error = ConnectionError("db down")

    with pytest.raises(HTTPException) as failed:
        await harness.call("resume")

    assert (failed.value.status_code, failed.value.detail) == (503, heartbeat_resume_request.NOT_STORED_DETAIL)
    assert harness.session.rollbacks == 1
    _assert_still_paused(harness, BUDGET, control_id)


# -- who may end a pause at once --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "superadmin"])
@pytest.mark.parametrize("paused_by", [BUDGET, "system:budget"])
async def test_an_admin_ends_an_automatic_pause_at_once(harness, role, paused_by):
    harness.agent(paused_by)

    await harness.call("resume", {**ADMIN, "role": role})

    assert (harness.state.status, harness.state.paused_by) == (ACTIVE, None)
    harness.scheduler.enable_agent.assert_awaited_once_with(AGENT, 60)
    assert harness.approvals == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "paused_by", ["00000000-0000-4000-8000-000000008733", "principal-1", "admin", "user", "user:alice"]
)
async def test_a_pause_a_person_made_ends_without_a_request(harness, paused_by):
    harness.agent(paused_by)

    await harness.call("resume")

    assert (harness.state.status, harness.state.paused_by, harness.state.paused_reason) == (ACTIVE, None, None)
    harness.scheduler.enable_agent.assert_awaited_once_with(AGENT, 60)
    assert harness.audit.results == ["attempted", "success"]
    assert harness.audit.events[0].actor_id == MANAGER["id"]
    assert harness.approvals == []


# -- the decision -----------------------------------------------------------


@pytest.mark.asyncio
async def test_an_approval_resumes_the_agent_and_the_audit_names_both_people(harness):
    harness.agent(BUDGET)
    asked = _body(await harness.call("resume"))

    await harness.decide()

    assert (harness.state.status, harness.state.paused_by, harness.state.paused_at) == (ACTIVE, None, None)
    harness.scheduler.enable_agent.assert_awaited_once_with(AGENT, 60)
    assert harness.audit.results == ["attempted", "success"]
    event = harness.audit.events[-1]
    assert (event.action, event.actor_id, event.resource_id) == ("agent.resume", ADMIN["id"], AGENT)
    named = {"approval_id": asked["approval_id"], "requested_by": f"user:{MANAGER['id']}"}
    assert named.items() <= harness.audit.details[-1].items()


@pytest.mark.asyncio
async def test_only_an_admin_may_approve_and_no_public_route_may_create_the_request(harness):
    harness.agent(BUDGET)
    await harness.call("resume")
    refused = AsyncMock()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("api.approval_gates_approver.audit_log", refused)
        with pytest.raises(HTTPException) as denied:
            await require_action_approver_role(harness.approvals[0], MANAGER)
        await require_action_approver_role(harness.approvals[0], ADMIN)

    assert denied.value.status_code == 403
    refused.assert_awaited_once()
    assert is_server_only_action(heartbeat_resume_request.ACTION)


@pytest.mark.asyncio
async def test_a_rejection_leaves_the_agent_paused(harness):
    control_id = harness.agent(BUDGET).control_id
    await harness.call("resume")

    approval = await harness.decide("reject")

    assert approval.status == ApprovalStatus.REJECTED.value
    _assert_still_paused(harness, BUDGET, control_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", [BUDGET, "budget_policy:policy-2", MANAGER["id"]])
async def test_an_approval_does_not_end_a_pause_made_after_the_request(harness, newer):
    harness.agent(BUDGET)
    await harness.call("resume")
    control_id = harness.agent(newer).control_id  # resumed meanwhile, then paused again

    with pytest.raises(ActionBlocked) as refusal:
        await harness.decide()

    assert refusal.value.detail == {"blocked_reason": "pause_ended"}
    assert harness.approvals[-1].status == ApprovalStatus.PENDING.value
    _assert_still_paused(harness, newer, control_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [HeartbeatStatus.TERMINATED, HeartbeatStatus.ERROR, HeartbeatStatus.ACTIVE])
async def test_an_approval_changes_nothing_once_the_agent_left_the_pause(harness, status):
    state = harness.agent(BUDGET)
    await harness.call("resume")
    state.status = status.value

    with pytest.raises(ActionBlocked) as refusal:
        await harness.decide()

    assert refusal.value.detail == {"blocked_reason": "pause_ended"}
    assert harness.approvals[-1].status == ApprovalStatus.PENDING.value
    assert state.status == status.value
    harness.scheduler.enable_agent.assert_not_called()


@pytest.mark.asyncio
async def test_a_pause_that_changed_after_the_check_is_left_alone(harness, monkeypatch):
    action = heartbeat_resume_request.ACTION
    passed = replace(approval_action_facts.ACTION_FACTS[action], check=AsyncMock(return_value=None))
    monkeypatch.setitem(approval_action_facts.ACTION_FACTS, action, passed)
    harness.agent(BUDGET)
    await harness.call("resume")
    control_id = harness.agent(BUDGET).control_id  # resumed meanwhile, then paused again

    await harness.decide()

    _assert_still_paused(harness, BUDGET, control_id)
    assert heartbeat_resume_request.NOT_UNDER_THIS_PAUSE_COMMENT in harness.comments


@pytest.mark.asyncio
async def test_an_approval_without_a_verified_approver_resumes_nothing(harness):
    control_id = harness.agent(BUDGET).control_id
    await harness.call("resume")
    await ApprovalGateService(harness.session).approve(harness.approvals[0].id, "boss", None, author_type="human")
    _assert_still_paused(harness, BUDGET, control_id)


@pytest.mark.asyncio
async def test_a_scheduler_failure_after_the_approval_puts_the_pause_back(harness):
    harness.agent(BUDGET)
    await harness.call("resume")
    harness.scheduler.enable_agent.side_effect = RuntimeError("no loop")

    await harness.decide()

    assert (harness.state.status, harness.state.paused_by) == (PAUSED, BUDGET)
    assert harness.audit.results == ["attempted", "failed"]
    assert any("did not complete" in comment for comment in harness.comments)


# -- the other ways out -----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("status", [PAUSED, ERROR])
async def test_the_config_route_does_not_end_an_automatic_pause(harness, status, enabled):
    harness.agent(BUDGET, status)

    with pytest.raises(HTTPException) as refused:
        await harness.configure(enabled)

    assert refused.value.status_code == 409
    assert (harness.state.status, harness.state.paused_by) == (status, BUDGET)
    harness.scheduler.enable_agent.assert_not_called()


@pytest.mark.asyncio
async def test_recovering_from_an_error_goes_back_to_the_automatic_pause(harness):
    control_id = harness.agent(BUDGET).control_id
    asked = _body(await harness.call("resume"))
    await harness.fail()
    assert (harness.state.status, harness.state.paused_by) == (ERROR, BUDGET)

    await harness.call("recover")

    _assert_still_paused(harness, BUDGET, control_id)
    assert (harness.state.paused_reason, harness.state.error_detail) == ("over budget", None)
    assert _body(await harness.call("resume")) == asked  # the same pause, so the same request
    await harness.decide()
    assert harness.state.status == ACTIVE


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [ACTIVE, HeartbeatStatus.DISABLED.value])
async def test_an_error_does_not_bring_back_the_record_of_a_pause_that_is_over(harness, status):
    control_id = harness.agent(BUDGET, status).control_id

    await harness.fail()

    state = harness.state
    assert (state.status, state.paused_by, state.paused_reason, state.paused_at) == (ERROR, None, None, None)
    assert state.control_id not in (None, control_id)
    await harness.call("recover")
    assert state.status == status  # an agent that was off before the error is off again (#24484)


@pytest.mark.asyncio
@pytest.mark.parametrize(("paused_by", "user"), [(BUDGET, ADMIN), (MANAGER["id"], MANAGER), (None, MANAGER)])
async def test_recovering_activates_for_an_admin_or_without_an_automatic_pause(harness, paused_by, user):
    harness.agent(paused_by, ERROR)
    await harness.call("recover", user)
    assert (harness.state.status, harness.state.paused_by) == (ACTIVE, None)
    harness.scheduler.enable_agent.assert_awaited_once_with(AGENT, 60)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [PAUSED, ERROR])
@pytest.mark.parametrize("user", [MANAGER, ADMIN])
async def test_pausing_by_hand_does_not_take_over_an_automatic_pause(harness, status, user):
    harness.agent(BUDGET, status)

    await harness.call("pause", user)

    assert (harness.state.status, harness.state.paused_by, harness.state.paused_reason) == (
        PAUSED,
        BUDGET,
        "over budget",
    )
    _body(await harness.call("resume"))


@pytest.mark.asyncio
async def test_pausing_by_hand_an_agent_that_runs_stores_the_person(harness):
    harness.agent(None, ACTIVE)
    await harness.call("pause")
    assert (harness.state.status, harness.state.paused_by, harness.state.paused_reason) == (
        PAUSED,
        MANAGER["id"],
        "my own pause",
    )


# -- an agent that was switched off is off again (#24484) --------------------


async def _approved(harness) -> None:
    await harness.call("resume")
    await harness.decide()


_WAYS_OUT = {
    "heartbeat route": lambda harness: harness.call("resume", ADMIN),
    "budget route": lambda harness: harness.budget_resume(),
    "approval": _approved,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("way", sorted(_WAYS_OUT))
@pytest.mark.parametrize("before", [OFF, ACTIVE])
async def test_the_end_of_a_budget_pause_restores_the_switch(harness, before, way):
    state = harness.agent(None, before)
    assert harness.budget_pause()
    assert state.status == PAUSED

    await _WAYS_OUT[way](harness)

    assert (state.status, state.paused_by, state.pre_pause_status) == (before, None, None)
    assert harness.scheduler.enable_agent.await_count == (1 if before == ACTIVE else 0)


@pytest.mark.asyncio
async def test_later_stops_keep_what_the_first_one_stored(harness):
    state = harness.agent(None, OFF)
    await harness.call("pause")  # a person first, then an error, then the budget
    await harness.fail()
    assert harness.budget_pause()

    await harness.call("resume", ADMIN)

    assert state.status == OFF
    harness.scheduler.enable_agent.assert_not_called()


# -- a pause that is ended directly, and its request ------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["resume", "budget", "recover"])
async def test_an_admin_who_ends_the_pause_directly_withdraws_its_request(harness, way):
    harness.agent(BUDGET)
    await harness.call("resume")
    if way == "recover":
        await harness.fail()

    await (harness.budget_resume() if way == "budget" else harness.call(way, ADMIN))

    (approval,) = harness.approvals
    assert (approval.status, approval.decided_by_user) == (ApprovalStatus.WITHDRAWN.value, ADMIN["id"])
    assert harness.state.status == ACTIVE
    harness.scheduler.enable_agent.assert_awaited_once_with(AGENT, 60)


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["resume", "budget"])
async def test_a_request_that_cannot_be_withdrawn_does_not_undo_the_resume(harness, monkeypatch, way):
    harness.agent(BUDGET)
    await harness.call("resume")
    monkeypatch.setattr(ApprovalGateService, "withdraw", AsyncMock(side_effect=ConnectionError("db down")))

    await (harness.budget_resume() if way == "budget" else harness.call("resume", ADMIN))

    assert harness.state.status == ACTIVE
    assert harness.approvals[0].status == ApprovalStatus.PENDING.value
    assert harness.audit.results == ["attempted", "success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("way", ["resume", "budget"])
async def test_a_direct_resume_the_scheduler_refuses_keeps_the_pause_and_its_request(harness, way):
    control_id = harness.agent(BUDGET).control_id
    asked = _body(await harness.call("resume"))
    harness.scheduler.enable_agent.side_effect = RuntimeError("no loop")

    with pytest.raises(HTTPException) as failed:
        await (harness.budget_resume() if way == "budget" else harness.call("resume", ADMIN))

    assert failed.value.status_code == 503
    assert (harness.state.status, harness.state.paused_by, harness.state.control_id) == (PAUSED, BUDGET, control_id)
    harness.scheduler.enable_agent.side_effect = None
    assert _body(await harness.call("resume")) == asked
    await harness.decide()
    assert harness.state.status == ACTIVE


@pytest.mark.asyncio
async def test_a_failed_reload_does_not_replace_the_error_of_the_resume(harness, monkeypatch):
    harness.agent(BUDGET)
    await harness.call("resume")
    approval = harness.approvals[0]
    approval.status = ApprovalStatus.APPROVED.value
    set_verified_decider(approval, uuid.UUID(ADMIN["id"]))
    harness.scheduler.enable_agent.side_effect = RuntimeError("no loop")

    def no_approval(row):
        if row is approval:
            raise ConnectionError("db down")

    harness.session.on_refresh = no_approval
    with pytest.raises(HTTPException) as failed:
        await heartbeat_resume_request.resume_approved_agent(approval, harness.session, harness.scheduler)
    assert failed.value.status_code == 503
