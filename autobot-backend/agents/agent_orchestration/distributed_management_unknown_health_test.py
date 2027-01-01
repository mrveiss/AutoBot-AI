# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24547: ``unknown`` is not a failed health check, so routing keeps the agent."""

from unittest.mock import MagicMock

from autobot_shared.time_utils import now_utc

from .distributed_management import DistributedAgentManager
from .types import DistributedAgentInfo


def test_an_agent_with_unknown_health_stays_in_service():
    manager = DistributedAgentManager(builtin_agents={}, health_check_interval=30.0)
    health = MagicMock()
    health.status.value = "unknown"
    agent = MagicMock()
    manager.distributed_agents["a1"] = DistributedAgentInfo(
        agent=agent, health=health, last_health_check=now_utc(), active_tasks=set()
    )

    assert manager.get_healthy_agents() == [agent]
