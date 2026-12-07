# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22824: budget-blocked / paused agents are not overdue-critical; the scheduler writes its tick."""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.health import probe
from llc.health.heartbeat_tick import LAST_TICK_KEY
from llc.models.budget import BUDGET_EXHAUSTED_SQL
from llc.scheduler.schedule_members import record_tick


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict = {}

    async def set(self, key, value):
        self.store[key] = value

    async def get(self, key):
        return self.store.get(key)

    async def zrangebyscore(self, *_args):
        return []


def _session_factory_returning(row, captured: list):
    session = MagicMock()

    async def _execute(statement):
        captured.append(str(statement))
        result = MagicMock()
        result.fetchone.return_value = row
        return result

    session.execute = _execute
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=MagicMock(return_value=ctx))


@pytest.mark.asyncio
async def test_overdue_query_excludes_paused_and_budget_blocked_agents():
    captured: list = []
    factory = _session_factory_returning((1, 0), captured)
    with patch.object(probe, "get_async_session_factory", factory):
        assert await probe._count_overdue_agents() == (1, 0)
    sql = captured[0]
    assert "n.heartbeat_enabled = true" in sql
    assert "n.status <> 'paused'" in sql
    assert "NOT EXISTS" in sql and "llc_agent_budgets" in sql
    assert BUDGET_EXHAUSTED_SQL in sql  # the probe embeds the one clause verbatim


def test_budget_blocked_stale_agent_is_degraded_at_most_never_down():
    # Query excludes the agent from critical; the used-up budget alone grades degraded.
    metrics = {
        "heartbeat_scheduler_running": True,
        "liveness_monitor_running": True,
        "session_checkpointer_running": True,
        "agents_overdue_degraded": 0,
        "agents_overdue_critical": 0,
        "budget_exhausted_companies": 1,
        "budget_warning_companies": 0,
        "pending_approvals_critical": 0,
    }
    assert probe._compute_status(metrics) == "degraded"


def test_running_agent_overdue_critical_still_down():
    metrics = {"heartbeat_scheduler_running": True, "agents_overdue_critical": 1}
    assert probe._compute_status(metrics) == "down"


@pytest.mark.asyncio
async def test_record_tick_writes_the_shared_key_and_probe_reads_it():
    redis = _FakeRedis()
    await record_tick(redis)
    assert LAST_TICK_KEY in redis.store
    with patch.object(probe, "get_async_redis_client", AsyncMock(return_value=redis)):
        age = await probe._scheduler_tick_age()
    assert age is not None and 0 <= age < 5


@pytest.mark.asyncio
async def test_record_tick_swallows_redis_errors():
    redis = MagicMock()
    redis.set = AsyncMock(side_effect=RuntimeError("down"))
    await record_tick(redis)


@pytest.mark.asyncio
async def test_dispatch_due_records_a_tick_every_poll():
    from llc.scheduler import heartbeat_scheduler as hs

    redis = _FakeRedis()
    before = time.time()
    with patch.object(hs, "get_async_redis_client", AsyncMock(return_value=redis)):
        await hs.LLCHeartbeatScheduler()._dispatch_due()
    assert float(redis.store[LAST_TICK_KEY]) >= before
