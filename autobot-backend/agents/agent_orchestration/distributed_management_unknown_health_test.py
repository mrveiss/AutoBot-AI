# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24547: ``unknown`` is not a failed health check, so routing keeps the agent."""

from unittest.mock import MagicMock

import pytest

from autobot_shared.time_utils import now_utc

from .distributed_management import DistributedAgentManager
from .types import CircuitState, DistributedAgentInfo


def test_an_agent_with_unknown_health_stays_in_service():
    manager = DistributedAgentManager(builtin_agents={}, health_check_interval=30.0)
    health = MagicMock()
    health.status.value = "unknown"
    agent = MagicMock()
    manager.distributed_agents["a1"] = DistributedAgentInfo(
        agent=agent, health=health, last_health_check=now_utc(), active_tasks=set()
    )

    assert manager.get_healthy_agents() == [agent]


def _unknown_agent(state: CircuitState):
    """A manager with one agent whose circuit is *state*, three failures counted and no probe out."""
    manager = DistributedAgentManager(builtin_agents={}, health_check_interval=30.0)
    health = MagicMock()
    health.status.value = "unknown"
    info = DistributedAgentInfo(agent=MagicMock(), health=health, last_health_check=now_utc(), active_tasks=set())
    info.circuit_state = state
    info.circuit_failure_count = 3
    info.circuit_opened_at = now_utc()
    manager.distributed_agents["a1"] = info
    return manager, info, health


@pytest.mark.parametrize("state", [CircuitState.CLOSED, CircuitState.OPEN, CircuitState.HALF_OPEN])
def test_unknown_health_is_neither_a_success_nor_a_failure(state):
    manager, info, health = _unknown_agent(state)
    opened_at, before = info.circuit_opened_at, info.last_health_check

    manager._process_health_result("a1", health, None)

    assert (info.circuit_state, info.circuit_failure_count, info.circuit_opened_at) == (state, 3, opened_at)
    assert info.health is health and info.last_health_check >= before


def test_a_half_open_probe_that_answers_unknown_frees_the_slot():
    manager, info, health = _unknown_agent(CircuitState.HALF_OPEN)
    assert manager.get_healthy_agents() == [info.agent]
    assert manager.get_healthy_agents() == []

    manager._process_health_result("a1", health, None)

    assert manager.get_healthy_agents() == [info.agent]
