# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The controls under ``/api/heartbeat`` and the budget rules act on the runs of Company OS (#24484).

The real gate, budget pause, resume and run creation on the SQLite harness. ``dispatch_run`` is a recorder, so no
adapter runs. The harness has no ``heartbeat_runs`` table: a run of the older scheduler would fail here.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from api import heartbeat
from api.heartbeat_controls import apply_resume
from api.heartbeat_scope import AgentScope
from llc.scheduler.dispatch_gate import dispatch_block_reason
from llc.scheduler.heartbeat_scheduler import LLCHeartbeatScheduler
from llc.tests import test_event_wakes_19582 as _wakes
from models.heartbeat import AgentRuntimeState, AgentWakeupRequest, HeartbeatStatus
from services import budget_policy
from services.budget_policy import PERIOD_MONTH, SCOPE_AGENT, BudgetPolicy, PolicyEvalResult
from services.delegated_heartbeat import NOT_RUNNABLE, DelegatedHeartbeat
from services.heartbeat_scheduler import NOT_ACTIVE
from testkit.fake_async_session import FakeAsyncSession, FakeResult
from tests.helpers._audit_double import AuditDouble

loop_factory = _wakes.factory
dispatched = _wakes.dispatched

pytestmark = pytest.mark.asyncio

ACTIVE = HeartbeatStatus.ACTIVE.value
OFF = HeartbeatStatus.DISABLED.value
PAUSED = HeartbeatStatus.PAUSED.value
ERROR = HeartbeatStatus.ERROR.value
TERMINATED = HeartbeatStatus.TERMINATED.value
SCOPE = AgentScope(company_id=None, platform_admin=True)


@pytest_asyncio.fixture
async def factory(loop_factory, monkeypatch):  # noqa: ANN001, ANN201
    """The loop's schema with the wakeup requests, connected to the budget rules as the startup does it."""
    async with loop_factory() as session:
        await session.run_sync(lambda sync: AgentWakeupRequest.__table__.create(sync.connection()))
        await session.commit()
    monkeypatch.setattr(budget_policy, "_session_factory", loop_factory)
    monkeypatch.setattr("services.audit.audit.record", AsyncMock())
    return loop_factory


@pytest.fixture
def controls(factory) -> DelegatedHeartbeat:  # noqa: ANN001
    return DelegatedHeartbeat(factory, LLCHeartbeatScheduler())


async def _agent(factory, heartbeat_status: str | None, **node):  # noqa: ANN001, ANN003, ANN202
    made = await _wakes._agent(factory, **node)
    if heartbeat_status is not None:
        async with factory() as session:
            session.add(AgentRuntimeState(id=uuid.uuid4(), agent_id=made.agent_id, status=heartbeat_status))
            await session.commit()
    return made


async def _reason(factory, node, **kwargs) -> str | None:  # noqa: ANN001, ANN003
    async with factory() as session:
        return await dispatch_block_reason(session, node.agent_id, node.company_id, node.status, **kwargs)


async def _state(session, agent_id: str) -> AgentRuntimeState:  # noqa: ANN001
    query = select(AgentRuntimeState).where(AgentRuntimeState.agent_id == agent_id)
    return (await session.execute(query)).scalar_one()


async def _requests(factory, agent_id: str) -> list[AgentWakeupRequest]:  # noqa: ANN001
    async with factory() as session:
        query = select(AgentWakeupRequest).where(AgentWakeupRequest.agent_id == agent_id)
        return list((await session.execute(query)).scalars())


async def _breach(agent_id: str) -> None:
    policy = BudgetPolicy(id="policy-1", scope=SCOPE_AGENT, scope_id=agent_id, period=PERIOD_MONTH, threshold_usd=1.0)
    over = PolicyEvalResult(policy=policy, current_spend_usd=2, pct_used=2, is_hard_stop=True, is_warning=False)
    await budget_policy.apply_action(over, agent_id)


# -- the gate ----------------------------------------------------------------


@pytest.mark.parametrize("status", [PAUSED, ERROR, TERMINATED])
async def test_a_stopped_heartbeat_stops_the_runs_of_company_os(factory, dispatched, status) -> None:  # noqa: ANN001
    node = await _agent(factory, status)
    assert await _reason(factory, node) == f"agent heartbeat is {status}"
    assert await _reason(factory, node, deliberate_only=True) is None  # its dead runs are still recovered


@pytest.mark.parametrize("status", [None, OFF, ACTIVE])
async def test_no_heartbeat_state_or_one_that_is_off_stops_nothing(factory, dispatched, status) -> None:  # noqa: ANN001
    assert await _reason(factory, await _agent(factory, status)) is None


async def test_a_state_that_cannot_be_read_is_not_permission_to_run(dispatched) -> None:  # noqa: ANN001
    session = FakeAsyncSession(results=[SQLAlchemyError("unreadable")])
    with pytest.raises(SQLAlchemyError, match="unreadable"):
        await dispatch_block_reason(session, "a1", uuid.uuid4(), "available")
    assert "agent_runtime_state" in str(session.statements[0])


async def test_an_event_wakes_an_agent_only_when_its_heartbeat_is_not_stopped(
    factory, dispatched  # noqa: ANN001
) -> None:
    paused, off = await _agent(factory, PAUSED), await _agent(factory, OFF)
    for node in (paused, off):
        await _wakes._item(factory, assignee=str(node.id))
    assert await _wakes._runs(factory, paused.agent_id) == []
    assert [agent["agent_id"] for agent, _, _ in dispatched] == [off.agent_id]


@pytest.mark.parametrize("before", [ACTIVE, OFF, None])
async def test_a_budget_rule_stops_the_agent_until_its_pause_ends(
    factory, dispatched, controls, before  # noqa: ANN001
) -> None:
    node = await _agent(factory, before)

    await _breach(node.agent_id)
    assert await _reason(factory, node) == "agent heartbeat is paused"

    async with factory() as session:
        with AuditDouble().patch():
            await apply_resume(session, await _state(session, node.agent_id), controls, "admin-1")
    assert await _reason(factory, node) is None
    async with factory() as session:
        assert (await _state(session, node.agent_id)).status == (before or OFF)


# -- a manual run and a wakeup -----------------------------------------------


async def test_a_manual_run_is_one_run_of_company_os(factory, dispatched, controls) -> None:  # noqa: ANN001
    node = await _agent(factory, ACTIVE)

    answer = await heartbeat.trigger_manual(node.agent_id, controls, SCOPE)

    assert answer == {"agent_id": node.agent_id, "status": "triggered"}
    (run,) = await _wakes._runs(factory, node.agent_id)
    ((agent, run_id, context),) = dispatched
    assert (agent["agent_id"], run_id, context) == (node.agent_id, run.id, {})


@pytest.mark.parametrize(
    ("heartbeat_status", "node", "detail"),
    [
        (None, {}, NOT_ACTIVE),
        (OFF, {}, NOT_ACTIVE),
        (PAUSED, {}, NOT_ACTIVE),
        (ACTIVE, {"status": "paused"}, "Cannot run: agent status is paused"),
    ],
)
async def test_a_manual_run_that_is_refused_says_why(
    factory, dispatched, controls, heartbeat_status, node, detail  # noqa: ANN001
) -> None:
    made = await _agent(factory, heartbeat_status, **node)
    with pytest.raises(HTTPException) as refused:
        await heartbeat.trigger_manual(made.agent_id, controls, SCOPE)
    assert (refused.value.status_code, refused.value.detail) == (409, detail)
    assert await _wakes._runs(factory, made.agent_id) == []
    assert dispatched == []


async def test_an_agent_the_runner_does_not_know_is_refused(factory, dispatched, controls) -> None:  # noqa: ANN001
    async with factory() as session:
        session.add(AgentRuntimeState(id=uuid.uuid4(), agent_id="nobody", status=ACTIVE))
        await session.commit()
    assert await controls.trigger_now("nobody") == NOT_RUNNABLE
    assert dispatched == []


async def test_a_wakeup_starts_one_run_and_is_consumed_by_it(factory, dispatched, controls) -> None:  # noqa: ANN001
    node = await _agent(factory, ACTIVE)

    request_id = await controls.wakeup(node.agent_id, priority=3, reason="manual_wakeup_ui")

    (run,) = await _wakes._runs(factory, node.agent_id)
    (request,) = await _requests(factory, node.agent_id)
    assert str(request.id) == request_id
    assert request.consumed_at is not None and request.consumed_by_run_id == run.id
    assert [run_id for _, run_id, _ in dispatched] == [run.id]


async def test_a_wakeup_of_an_agent_that_may_not_run_stays_pending(
    factory, dispatched, controls  # noqa: ANN001
) -> None:
    node = await _agent(factory, OFF)
    await controls.wakeup(node.agent_id, reason="manual_wakeup_ui")
    (request,) = await _requests(factory, node.agent_id)
    assert request.consumed_at is None
    assert dispatched == []


async def test_a_wakeup_is_kept_when_the_run_cannot_be_made(factory) -> None:  # noqa: ANN001
    node = await _agent(factory, ACTIVE)
    runner = MagicMock(trigger_manual=AsyncMock(side_effect=ConnectionError("db down")))

    request_id = await DelegatedHeartbeat(factory, runner).wakeup(node.agent_id)

    (request,) = await _requests(factory, node.agent_id)
    assert (str(request.id), request.consumed_at) == (request_id, None)
    runner.dispatch_run.assert_not_called()


async def test_a_request_gives_the_run_its_task_and_nothing_else(factory, dispatched, controls) -> None:  # noqa: ANN001
    node = await _agent(factory, ACTIVE)
    asked = {"task_id": "T-1", "workspace_dir": "elsewhere", "replay": True}
    async with factory() as session:
        state = await _state(session, node.agent_id)
        session.add(
            AgentWakeupRequest(id=uuid.uuid4(), agent_id=node.agent_id, runtime_state_id=state.id, context=asked)
        )
        await session.commit()

    assert await controls.trigger_now(node.agent_id) is None

    assert [context for _, _, context in dispatched] == [{"task_id": "T-1"}]


async def test_the_run_is_started_only_after_it_is_stored() -> None:
    session = FakeAsyncSession(results=[FakeResult([AgentRuntimeState(agent_id="a1", status=ACTIVE)])])
    commits_at_start: list[int] = []
    runner = MagicMock(
        trigger_manual=AsyncMock(return_value=(SimpleNamespace(id=uuid.uuid4()), {"agent_id": "a1"})),
        dispatch_run=MagicMock(side_effect=lambda *_: commits_at_start.append(session.commits)),
    )
    assert await DelegatedHeartbeat(lambda: session, runner).trigger_now("a1") is None
    assert commits_at_start == [1]


async def test_the_controls_have_no_loop_to_start(controls) -> None:  # noqa: ANN001
    with pytest.raises(RuntimeError):
        await controls.start()
