# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A budget's pause is an automatic one, and the same budget pausing again keeps it (#8734)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from models.heartbeat import AgentRuntimeState, HeartbeatStatus, holds_automatic_pause
from services import budget_policy
from services.budget_policy import PERIOD_MONTH, SCOPE_AGENT, BudgetPolicy, PolicyEvalResult
from testkit.fake_async_session import FakeAsyncSession, FakeResult

POLICY = BudgetPolicy(id="policy-1", scope=SCOPE_AGENT, scope_id="a1", period=PERIOD_MONTH, threshold_usd=1.0)


@pytest.fixture
def store(monkeypatch):
    """The sessions ``pause_agent`` opens; each one reads the row in ``store.row``."""

    class Store:
        row: AgentRuntimeState | None = None
        session: FakeAsyncSession
        audit = AsyncMock()

        def open(self) -> FakeAsyncSession:
            self.session = FakeAsyncSession(results=[FakeResult([self.row] if self.row else [])])
            return self.session

        async def breach(self, policy: BudgetPolicy = POLICY) -> None:
            over = PolicyEvalResult(policy=policy, current_spend_usd=2, pct_used=2, is_hard_stop=True, is_warning=True)
            await budget_policy.apply_action(over, "a1")

        @property
        def recorded(self) -> list[str]:
            return [call.args[0].action for call in self.audit.await_args_list]

    made = Store()
    made.audit = AsyncMock()
    monkeypatch.setattr(budget_policy, "_session_factory", made.open)
    monkeypatch.setattr("services.audit.audit.record", made.audit)
    return made


def _row(status: HeartbeatStatus, paused_by: str | None = None) -> AgentRuntimeState:
    return AgentRuntimeState(
        id=uuid.uuid4(), agent_id="a1", status=status.value, paused_by=paused_by, control_id=uuid.uuid4()
    )


@pytest.mark.asyncio
async def test_a_hard_stop_stores_an_automatic_pause_for_a_new_agent(store):
    await store.breach()
    (state,) = store.session.added
    assert (state.status, state.paused_by) == (HeartbeatStatus.PAUSED.value, "budget_policy:policy-1")
    assert state.control_id is not None and state.paused_at is not None
    assert holds_automatic_pause(state)
    assert state.pre_pause_status == HeartbeatStatus.DISABLED.value  # a new agent's heartbeat is off (#24484)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        (HeartbeatStatus.ACTIVE, None),
        (HeartbeatStatus.ERROR, None),
        (HeartbeatStatus.PAUSED, "alice"),
        (HeartbeatStatus.PAUSED, "budget_policy:policy-0"),
    ],
)
async def test_a_hard_stop_replaces_any_other_state(store, row):
    store.row = _row(*row)
    before = store.row.control_id
    await store.breach()
    assert holds_automatic_pause(store.row)
    assert store.row.paused_by == "budget_policy:policy-1"
    assert store.row.control_id != before
    assert store.recorded == ["budget.threshold_breach", "agent.budget_paused"]


@pytest.mark.asyncio
async def test_the_same_budget_again_keeps_the_pause_and_the_wakeups_that_wait_for_its_end(store):
    store.row = _row(HeartbeatStatus.PAUSED, "budget_policy:policy-1")
    store.row.paused_reason = "first"
    before = store.row.control_id
    await store.breach()
    assert (store.row.control_id, store.row.paused_reason) == (before, "first")
    assert [stmt.is_delete for stmt in store.session.statements] == [False]
    assert store.recorded == ["budget.threshold_breach"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("row", "drains"),
    [(None, True), ((HeartbeatStatus.ACTIVE, None), True), ((HeartbeatStatus.PAUSED, "alice"), False)],
    ids=["new", "active", "already paused"],
)
async def test_only_the_beginning_of_a_pause_drains_the_wakeups(store, row, drains):
    store.row = _row(*row) if row else None
    await store.breach()
    assert any(stmt.is_delete for stmt in store.session.statements) is drains


class _FirstRowTaken(FakeAsyncSession):
    """Another transaction stores the agent's first row between the read and the insert."""

    taken = False

    async def flush(self, objects=None) -> None:
        if self.added and not self.taken:
            self.taken = True
            raise IntegrityError("INSERT", {}, Exception("duplicate agent_id"))
        await super().flush(objects)


@pytest.mark.asyncio
async def test_a_pause_counts_when_the_first_row_is_stored_at_the_same_time(store, monkeypatch):
    theirs = _row(HeartbeatStatus.ACTIVE)
    session = _FirstRowTaken(results=[FakeResult([]), FakeResult([theirs])])
    monkeypatch.setattr(budget_policy, "_session_factory", lambda: session)
    await store.breach()
    assert (theirs.status, theirs.paused_by) == (HeartbeatStatus.PAUSED.value, "budget_policy:policy-1")
    assert session.taken and session.committed
    assert store.recorded == ["budget.threshold_breach", "agent.budget_paused"]


@pytest.mark.asyncio
async def test_a_rule_asks_for_the_database_when_the_start_did_not_give_it_one(store, monkeypatch):
    store.row = _row(HeartbeatStatus.ACTIVE)
    monkeypatch.setattr(budget_policy, "_session_factory", None)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: store.open)
    await store.breach()
    assert store.row.status == HeartbeatStatus.PAUSED.value


@pytest.mark.asyncio
async def test_a_terminated_agent_stays_terminated(store):
    store.row = _row(HeartbeatStatus.TERMINATED, "alice")
    await store.breach()
    assert (store.row.status, store.row.paused_by) == (HeartbeatStatus.TERMINATED.value, "alice")
    assert store.recorded == ["budget.threshold_breach"]


@pytest.mark.asyncio
async def test_the_pause_takes_the_row_lock(store):
    store.row = _row(HeartbeatStatus.ACTIVE)
    await store.breach()
    assert "FOR UPDATE" in str(store.session.statements[0].compile(dialect=postgresql.dialect()))
