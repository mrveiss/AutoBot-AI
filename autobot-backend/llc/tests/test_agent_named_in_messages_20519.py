# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A message that tells a person to act on an agent names it, with the id second (#20519)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from llc.api.agents import _agent_row
from llc.api.companies import _compose_agent_node
from llc.scheduler.liveness_monitor import LivenessMonitor
from llc.services.agent_reference import agent_reference, held_by
from llc.services.approval_hooks import ApprovalHookError, _budget_override_approved
from llc.services.controls_service import AgentNotPausableError, ControlsService
from llc.services.handoff import HandoffNotAllowed, HandoffService
from llc.tests import test_llc_org_chart as _org_chart_harness
from llc.tests.test_pause_already_paused_21056 import _AgentSession, _log
from models.agent_org import AgentOrgNode
from testkit.fake_async_session import FakeAsyncSession, FakeResult

engine = _org_chart_harness.engine
session_factory = _org_chart_harness.session_factory

pytestmark = pytest.mark.asyncio

COMPANY = uuid.uuid4()


async def _alex(session, slug: str) -> AgentOrgNode:
    node = AgentOrgNode(id=uuid.uuid4(), company_id=COMPANY, agent_id=slug, name="Alex", org_role="worker")
    session.add(node)
    await session.flush()
    return node


async def test_same_named_agents_are_told_apart_and_a_removed_one_is_its_ref(session_factory):  # noqa: ANN001
    async with session_factory() as session:
        first = await _alex(session, "alex-1")
        await _alex(session, "alex-2")
        assert await agent_reference(session, str(COMPANY), "alex-1") == "Alex (alex-1)"
        assert await agent_reference(session, str(COMPANY), "alex-2") == "Alex (alex-2)"
        assert await agent_reference(session, COMPANY, first.id) == f"Alex ({first.id})"
        assert await agent_reference(session, COMPANY, "ghost-9") == "ghost-9"
        assert await agent_reference(session, str(uuid.uuid4()), "alex-1") == "alex-1"


async def test_a_claim_refusal_names_the_holding_agent(session_factory):  # noqa: ANN001
    async with session_factory() as session:
        node = await _alex(session, "alex-1")
        told = await held_by(session, COMPANY, "WI-1", "is already claimed", f"agent {node.id}")
        person = await held_by(session, COMPANY, "WI-1", "is already claimed", "user u-1")
    assert told == f"Work item WI-1 is already claimed by agent Alex ({node.id})"
    assert person == "Work item WI-1 is already claimed by user u-1"


async def test_a_refused_pause_names_the_agent():
    class _Named(_AgentSession):
        async def execute(self, statement, params=None, **kw):
            if str(statement).startswith("SELECT agent_org_nodes.name"):
                return FakeResult(["Alex"])
            return await super().execute(statement, params, **kw)

    with pytest.raises(AgentNotPausableError) as refused:
        await ControlsService(activity_log=_log()).pause_agent(
            _Named(status="terminated"), str(COMPANY), "alex-1", "user-1"
        )
    assert "Alex (alex-1)" in str(refused.value)


async def test_the_recovery_item_names_the_agent(session_factory):  # noqa: ANN001
    service = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4())), get=AsyncMock())
    async with session_factory() as session:
        await _alex(session, "alex-1")
        with (
            patch("llc.scheduler.liveness_monitor.get_work_item_service", return_value=service),
            patch.object(LivenessMonitor, "_resolve_manager", new=AsyncMock(return_value=None)),
        ):
            await LivenessMonitor(poll_interval=9999)._create_recovery_item(
                session, SimpleNamespace(id=uuid.uuid4()), None, str(COMPANY), "alex-1"
            )
    title = service.create.await_args.kwargs.get("title") or str(service.create.await_args)
    assert "Alex (alex-1)" in title


async def test_a_handoff_by_an_agent_that_holds_nothing_names_it():
    unheld = SimpleNamespace(assignee_agent_id=None)
    session = FakeAsyncSession(results=[FakeResult([unheld]), FakeResult(["Alex"])])
    with pytest.raises(HandoffNotAllowed) as refused:
        await HandoffService()._get_agent_held(session, str(uuid.uuid4()), "alex-1", str(COMPANY))
    assert "Agent Alex (alex-1) does not hold checkout" in str(refused.value)


async def test_a_budget_override_for_an_agent_without_a_budget_names_it():
    session = FakeAsyncSession(results=[FakeResult([]), FakeResult(["Alex"])])
    approval = SimpleNamespace(context={"agent_id": "alex-1", "budget_limit": "5"}, company_id=COMPANY)
    with pytest.raises(ApprovalHookError) as refused:
        await _budget_override_approved(session, approval, uuid.uuid4())
    assert str(refused.value) == "agent Alex (alex-1) has no budget in this company"


async def test_the_agent_list_and_the_org_chart_give_an_untitled_agent_the_same_title():
    node = SimpleNamespace(
        id=uuid.uuid4(),
        agent_id="alex-1",
        name="Alex",
        org_role="worker",
        title=None,
        status="available",
        adapter_type="autobot_agent",
        adapter_config={},
        heartbeat_enabled=True,
        last_heartbeat_at=None,
        reports_to=None,
        created_by_user_id=None,
    )
    assert _agent_row(node, None)["title"] == _compose_agent_node(node, None, None, 0).title == "worker"
