# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The start of the heartbeat connects the agent controls and the budget rules, whichever scheduler runs (#24484).

The real ``_init_heartbeat_scheduler`` runs here; only the two schedulers' ``start`` and the database are stand-ins.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import heartbeat
from initialization.lifespan import _init_heartbeat_scheduler
from llc.scheduler.heartbeat_scheduler import LLCHeartbeatScheduler, get_heartbeat_scheduler
from services import budget_policy
from services.delegated_heartbeat import DelegatedHeartbeat
from services.heartbeat_scheduler import HeartbeatScheduler


@pytest.fixture
def boot(monkeypatch):
    """A process that has connected nothing yet; ``start()`` runs the startup step once."""
    made = SimpleNamespace(
        factory=MagicMock(name="session factory"),
        company_os_start=AsyncMock(),
        legacy_start=AsyncMock(),
        seed=AsyncMock(),
        app=SimpleNamespace(state=SimpleNamespace()),
    )
    made.start = lambda: _init_heartbeat_scheduler(made.app)
    monkeypatch.setattr(heartbeat, "_scheduler", None)
    monkeypatch.setattr(budget_policy, "_session_factory", None)
    monkeypatch.setattr(budget_policy, "seed_default_policies", made.seed)
    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: made.factory)
    monkeypatch.setattr(LLCHeartbeatScheduler, "start", made.company_os_start)
    monkeypatch.setattr(HeartbeatScheduler, "start", made.legacy_start)
    monkeypatch.setattr(get_heartbeat_scheduler(), "_after_poll", None)
    return made


@pytest.mark.asyncio
async def test_a_normal_start_connects_the_agent_controls(boot):
    await boot.start()

    controls = heartbeat._get_scheduler()
    assert isinstance(controls, DelegatedHeartbeat)
    assert controls._runner is get_heartbeat_scheduler()
    assert controls._session_factory is boot.factory


@pytest.mark.asyncio
async def test_a_normal_start_lets_the_poll_start_the_pending_wakeups(boot):
    await boot.start()
    assert get_heartbeat_scheduler()._after_poll == heartbeat._get_scheduler().start_pending


@pytest.mark.asyncio
async def test_a_normal_start_connects_the_budget_rules(boot):
    await boot.start()
    assert budget_policy._session_factory is boot.factory


@pytest.mark.asyncio
async def test_a_normal_start_runs_one_scheduler_and_creates_no_rule(boot):
    await boot.start()
    boot.company_os_start.assert_awaited_once()
    boot.legacy_start.assert_not_awaited()
    boot.seed.assert_not_awaited()
    assert boot.app.state.heartbeat_scheduler is get_heartbeat_scheduler()  # the one that is stopped at shutdown


@pytest.mark.asyncio
async def test_controls_that_cannot_be_connected_answer_503_and_start_no_other_scheduler(boot, monkeypatch):
    monkeypatch.setattr(heartbeat, "configure_scheduler", MagicMock(side_effect=RuntimeError("broken")))

    await boot.start()

    boot.legacy_start.assert_not_awaited()
    assert boot.app.state.heartbeat_scheduler is get_heartbeat_scheduler()
    with pytest.raises(HTTPException) as unconnected:
        heartbeat._get_scheduler()
    assert unconnected.value.status_code == 503
    assert get_heartbeat_scheduler()._after_poll is None  # no run starts that nobody could stop
    assert budget_policy._session_factory is boot.factory


@pytest.mark.asyncio
async def test_budget_rules_without_a_database_at_the_start_stop_nothing_else_and_ask_again(boot, monkeypatch):
    asked = MagicMock(side_effect=[RuntimeError("not there yet"), boot.factory, boot.factory])
    monkeypatch.setattr("user_management.database.get_async_session_factory", asked)

    await boot.start()

    boot.legacy_start.assert_not_awaited()
    assert isinstance(heartbeat._get_scheduler(), DelegatedHeartbeat)
    assert budget_policy._sessions() is boot.factory


@pytest.mark.asyncio
async def test_without_company_os_the_older_scheduler_runs_and_both_are_connected(boot):
    boot.company_os_start.side_effect = RuntimeError("not available")

    await boot.start()

    boot.legacy_start.assert_awaited_once()
    boot.seed.assert_awaited_once()
    assert type(heartbeat._get_scheduler()) is HeartbeatScheduler
    assert boot.app.state.heartbeat_scheduler is heartbeat._get_scheduler()
    assert budget_policy._session_factory is boot.factory
