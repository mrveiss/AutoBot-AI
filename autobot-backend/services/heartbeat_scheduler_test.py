# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The legacy heartbeat scheduler refuses a Company OS agent the dispatch gate refuses (#19971, #19240)."""

import sys
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from llc.models.enums import LLCAgentStatus
from llc.scheduler import dispatch_gate
from models.heartbeat import WakeupTrigger
from services.heartbeat_scheduler import HeartbeatScheduler
from testkit.fake_async_session import FakeAsyncSession, FakeResult

COMPANY = uuid.uuid4()


def _scheduler(session, *, node):
    """A scheduler whose one session answers: the node row (or none), nothing else."""
    session.results.append(FakeResult([node] if node else []))
    scheduler = HeartbeatScheduler(lambda: session)
    scheduler._should_skip_heartbeat = AsyncMock(return_value=False)
    scheduler._start_run = AsyncMock(return_value=(uuid.uuid4(), uuid.uuid4(), 1, "jwt", None))
    scheduler._invoke_agent = AsyncMock(return_value=("completed", None, {}))
    scheduler._finalize_run = AsyncMock()
    return scheduler


def _quiet_gate(monkeypatch, *, over_budget=False):
    monkeypatch.setattr(dispatch_gate, "_pause_flag_reason", AsyncMock(return_value=None))
    monkeypatch.setattr(dispatch_gate, "_organization_off_reason", AsyncMock(return_value=None))
    budget = MagicMock(check_budget=AsyncMock(return_value=(0, over_budget, False)))
    monkeypatch.setattr(dispatch_gate, "get_budget_service", lambda: budget)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [LLCAgentStatus.PAUSED.value, LLCAgentStatus.TERMINATED.value])
async def test_paused_or_terminated_company_agent_starts_no_run(monkeypatch, status):
    _quiet_gate(monkeypatch)
    scheduler = _scheduler(FakeAsyncSession(), node=(COMPANY, status))
    await scheduler._run_once("slug-1", WakeupTrigger.MANUAL)
    scheduler._start_run.assert_not_awaited()
    scheduler._invoke_agent.assert_not_awaited()


@pytest.mark.asyncio
async def test_over_budget_company_agent_starts_no_run(monkeypatch):
    _quiet_gate(monkeypatch, over_budget=True)
    scheduler = _scheduler(FakeAsyncSession(), node=(COMPANY, LLCAgentStatus.AVAILABLE.value))
    await scheduler._run_once("slug-1", WakeupTrigger.MANUAL)
    scheduler._start_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_available_company_agent_within_budget_runs(monkeypatch):
    _quiet_gate(monkeypatch)
    scheduler = _scheduler(FakeAsyncSession(), node=(COMPANY, LLCAgentStatus.AVAILABLE.value))
    await scheduler._run_once("slug-1", WakeupTrigger.MANUAL)
    scheduler._start_run.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_with_no_company_node_is_not_judged_by_the_gate():
    scheduler = _scheduler(FakeAsyncSession(), node=None)
    await scheduler._run_once("legacy-only", WakeupTrigger.INTERVAL)
    scheduler._start_run.assert_awaited_once()


@pytest.mark.asyncio
async def test_node_with_unloadable_gate_starts_no_run(monkeypatch):
    monkeypatch.setitem(sys.modules, "llc.scheduler.dispatch_gate", None)
    scheduler = _scheduler(FakeAsyncSession(), node=(COMPANY, LLCAgentStatus.AVAILABLE.value))
    await scheduler._run_once("company-agent", WakeupTrigger.INTERVAL)
    scheduler._start_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_raising_raises_and_starts_no_run(monkeypatch):
    monkeypatch.setattr(dispatch_gate, "dispatch_block_reason", AsyncMock(side_effect=RuntimeError("gate down")))
    scheduler = _scheduler(FakeAsyncSession(), node=(COMPANY, LLCAgentStatus.AVAILABLE.value))
    with pytest.raises(RuntimeError, match="gate down"):
        await scheduler._run_once("company-agent", WakeupTrigger.INTERVAL)
    scheduler._start_run.assert_not_awaited()


@pytest.mark.asyncio
async def test_node_query_raising_raises_and_starts_no_run():
    session = FakeAsyncSession()
    session.execute = AsyncMock(side_effect=RuntimeError("db down"))
    scheduler = _scheduler(session, node=None)
    with pytest.raises(RuntimeError, match="db down"):
        await scheduler._run_once("company-agent", WakeupTrigger.INTERVAL)
    scheduler._start_run.assert_not_awaited()
