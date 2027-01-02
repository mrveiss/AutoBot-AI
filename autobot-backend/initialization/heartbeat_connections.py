# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the heartbeat needs connected at startup, whichever scheduler runs the agents (#24484).

Lives beside ``lifespan.py`` because that file is at its size ceiling. A connection that fails is logged as an error
and changes nothing else: the startup goes on, and no other scheduler is started for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

if TYPE_CHECKING:
    from services.delegated_heartbeat import AgentRunner

logger = get_logger(__name__)


def connect_budget_rules() -> None:
    """Give the budget rules the database, so that a rule can pause an agent (GH#6470)."""
    try:
        from services.budget_policy import configure_session_factory
        from user_management.database import get_async_session_factory

        configure_session_factory(get_async_session_factory())
    except Exception as exc:
        logger.error(
            "Heartbeat: the budget rules have no database yet, each pause asks again: %s", describe_failure(exc)
        )


def connect_agent_controls(runner: "AgentRunner") -> None:
    """Connect the routes under ``/api/heartbeat`` to *runner*, the scheduler that runs the agents.

    Its poll also starts the runs for wakeup requests that are still pending.
    """
    try:
        from api.heartbeat import configure_scheduler
        from services.delegated_heartbeat import DelegatedHeartbeat
        from user_management.database import get_async_session_factory

        controls = DelegatedHeartbeat(get_async_session_factory(), runner)
        configure_scheduler(controls)  # first: the poll starts nothing while the controls answer 503
        runner.after_each_poll(controls.start_pending)
    except Exception as exc:
        logger.error("Heartbeat: the agent controls answer 503, the connection failed: %s", describe_failure(exc))
