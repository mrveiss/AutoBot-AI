# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AgentTerminalSession.has_running_task() is a live signal, not a stub (#16947).

`running_command_task` was declared on the dataclass but never assigned
anywhere outside `models.py` -- `has_running_task()` (and so
`sync_session_presence`'s busy signal) was always False in production.
`CommandExecutor.execute_in_pty` is the one place both `_execute_auto_approved_command` and
`_run_approved_command_body` reach the executor (#20249 moved the tracking there, after the session lock is held),
so fixing it there covers both the auto-approved and human-approved paths.
"""

import asyncio

import pytest

from services.agent_terminal.models import AgentTerminalSession
from services.agent_terminal.command_executor import CommandExecutor
from services.command_approval_manager import AgentRole

pytestmark = pytest.mark.asyncio


def _session() -> AgentTerminalSession:
    return AgentTerminalSession(
        session_id="term-16947",
        agent_id="agent-16947",
        agent_role=AgentRole.CHAT_AGENT,
        conversation_id="conv-16947",
    )


async def test_has_running_task_is_true_only_for_the_commands_span():
    executor = CommandExecutor()
    session = _session()
    assert session.has_running_task() is False

    release = asyncio.Event()
    seen_busy_mid_command = False

    async def _slow_execute_in_pty(_session, _command, _timeout):
        nonlocal seen_busy_mid_command
        seen_busy_mid_command = session.has_running_task()
        await release.wait()
        return {"status": "success"}

    executor._execute_in_pty_locked = _slow_execute_in_pty

    run = asyncio.ensure_future(executor.execute_in_pty(session, "echo hi"))
    await asyncio.sleep(0)  # let execute_in_pty take the lock and start the command
    release.set()
    result = await run

    assert result == {"status": "success"}
    assert seen_busy_mid_command is True
    assert session.has_running_task() is False


async def test_has_running_task_clears_even_when_the_executor_raises():
    executor = CommandExecutor()
    session = _session()

    async def _raising_execute_in_pty(_session, _command, _timeout):
        raise RuntimeError("pty boom")

    executor._execute_in_pty_locked = _raising_execute_in_pty

    with pytest.raises(RuntimeError, match="pty boom"):
        await executor.execute_in_pty(session, "echo hi")

    assert session.has_running_task() is False
