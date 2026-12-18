# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cancelling a turn stops the terminal command it was waiting on (#17273).

The agent's shell is a long-lived PTY that outlives any task. When a chat turn
was cancelled the executor stopped polling for the command's exit code and left
the command running in the shell -- a stop button that stopped nothing the user
could see. The executor now sends Ctrl+C to the PTY on cancellation.
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import services.simple_pty as simple_pty_module
from services.agent_terminal import command_executor as executor_module
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import AgentTerminalSession
from services.agent_terminal.session_workspace import user_workspace
from services.command_approval_manager import AgentRole
from testkit.agent_terminal_workspace import COMPANY
from tests.helpers._fake_pty_shell import WORKSPACE, FakeManager, FakeShell, bounded


@pytest.fixture(autouse=True)
def _session_in_its_workspace(monkeypatch, request):
    """These tests are about cancelling, not workspaces: the session resolves to the fake shell's workspace.

    A session with neither a chat nor an authenticated user and organization is refused on purpose (#22605); the
    refusal has its own tests (command_executor_17074_test, session_workspace_23105_test). A test that asks for the
    ``leasing`` fixture resolves its workspace through the real path instead.
    """
    if "leasing" in request.fixturenames:  # a test that leases a real workspace resolves it through the real path
        return
    monkeypatch.setattr(executor_module, "session_workspace_dir", AsyncMock(return_value=WORKSPACE))


async def _start(monkeypatch, shell):
    manager = FakeManager(shell)
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", manager)
    monkeypatch.setattr(session_workspace, "simple_pty_manager", manager)
    session = AgentTerminalSession(
        session_id="s-1", agent_id="agent-1", agent_role=AgentRole.CHAT_AGENT, pty_session_id="pty-1"
    )
    task = asyncio.ensure_future(CommandExecutor().execute_in_pty(session, "sleep 999", timeout=30.0))
    await bounded(_typed(task, shell))
    return task


async def _typed(task, shell):
    """Return once the command is typed; fail at once if the executor finished (refused) without typing it."""
    while not any("sleep 999" in w for w in shell.writes):
        assert not task.done(), f"the executor returned before typing the command: {task.result()}"
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_cancelling_the_wait_interrupts_the_running_command(monkeypatch):
    shell = FakeShell(hangs={"sleep 999"})
    task = await _start(monkeypatch, shell)
    assert "\x03" not in shell.writes

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await bounded(task)

    assert "\x03" in shell.writes, "the command must receive Ctrl+C, not be left running in the shell"


@pytest.mark.asyncio
async def test_a_command_that_finishes_is_not_interrupted(monkeypatch):
    shell = FakeShell(results={"sleep 999": ("done", 0)})
    task = await _start(monkeypatch, shell)

    result = await bounded(task)

    assert result["status"] == "success"
    assert "\x03" not in shell.writes


@pytest.mark.asyncio
async def test_a_session_with_an_authenticated_user_and_organization_runs_its_command_in_its_leased_workspace(
    leasing, monkeypatch
):
    """No workspace patch (#22605): the PR's real path resolves the principal's own workspace and the command runs."""
    workspace = await user_workspace("p-alice", COMPANY, "probe:cancel-test")  # the directory the executor resolves
    assert Path(workspace).is_relative_to(leasing.root)
    shell = FakeShell(results={"ls": ("a.txt", 0)})
    shell.start_cwd = workspace
    manager = FakeManager(shell)
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", manager)
    monkeypatch.setattr(session_workspace, "simple_pty_manager", manager)
    session = AgentTerminalSession(
        session_id="s-1",
        agent_id="agent-1",
        agent_role=AgentRole.CHAT_AGENT,
        pty_session_id="pty-1",
        principal_id="p-alice",
        tenant_id=COMPANY,
    )

    result = await bounded(CommandExecutor().execute_in_pty(session, "ls", timeout=30.0))

    assert result["status"] == "success", result
    assert any("ls" in w for w in shell.writes) and not manager.created, "typed into the leased shell, no new one"
    executor_leases = [c.kwargs for c in leasing.taken.await_args_list if c.kwargs["holder"] == "agent:s-1"]
    assert executor_leases and all(k["owner"] == "user:p-alice" for k in executor_leases)
