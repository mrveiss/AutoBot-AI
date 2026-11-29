# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One command at a time in a session's PTY, whichever path started it (#20249).

A run-line command skips the pending-approval check, so it can run while another command waits for approval;
the approved command then runs too. Both reach ``CommandExecutor.execute_in_pty``, which holds a per-session
lock for the execution only: a pending approval holds nothing, a cancelled command releases it.
"""

import asyncio

import pytest

import services.simple_pty as simple_pty_module
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import AgentTerminalSession
from services.command_approval_manager import AgentRole
from tests.helpers._fake_pty_shell import FakeManager, FakeShell

SLOW = "sleep 5"


def _session(session_id="s-1", pty="pty-1"):
    return AgentTerminalSession(
        session_id=session_id, agent_id="agent-1", agent_role=AgentRole.CHAT_AGENT, pty_session_id=pty
    )


async def _until(predicate):
    for _ in range(300):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition never held")


def _typed(shell, command):
    return any(command in w for w in shell.writes)


@pytest.mark.asyncio
async def test_two_commands_in_one_session_never_overlap(monkeypatch):
    shell = FakeShell(finishes_after=(SLOW, 0.3), results={SLOW: ("a", 0), "echo b": ("b", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()

    first = asyncio.ensure_future(executor.execute_in_pty(session, SLOW))
    await _until(lambda: _typed(shell, SLOW))
    second = asyncio.ensure_future(executor.execute_in_pty(session, "echo b"))
    await asyncio.sleep(0.1)
    assert not _typed(shell, "echo b"), "the second command must wait for the first to finish"

    assert (await first)["status"] == "success"
    assert (await second)["status"] == "success"
    assert _typed(shell, "echo b")


@pytest.mark.asyncio
async def test_a_pending_approval_holds_no_lock_but_the_approved_command_waits(monkeypatch):
    shell = FakeShell(finishes_after=(SLOW, 0.3), results={SLOW: ("a", 0), "echo held": ("h", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()
    session.pending_approval = {"command_id": "c-1", "command": "echo held"}  # waiting; nothing is executing

    run_line = asyncio.ensure_future(executor.execute_in_pty(session, SLOW))
    await _until(lambda: _typed(shell, SLOW))
    assert executor._exec_lock(session.session_id).locked()  # the run-line command holds it; the approval does not
    approved = asyncio.ensure_future(executor.execute_in_pty(session, "echo held"))
    await asyncio.sleep(0.1)
    assert not _typed(shell, "echo held"), "the approved command must wait for the running one"

    assert (await run_line)["status"] == "success"
    assert (await approved)["status"] == "success"
    assert not executor._exec_lock(session.session_id).locked()


@pytest.mark.asyncio
async def test_a_cancelled_command_releases_the_lock(monkeypatch):
    shell = FakeShell(hangs={"sleep 999"}, results={"echo next": ("n", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()

    hung = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 999", timeout=30.0))
    await _until(lambda: _typed(shell, "sleep 999"))
    waiting = asyncio.ensure_future(executor.execute_in_pty(session, "echo next"))
    await asyncio.sleep(0.05)
    assert not waiting.done()

    hung.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hung
    shell.busy = False  # Ctrl+C ended it, as in a real shell
    assert (await asyncio.wait_for(waiting, 5))["status"] == "success"


@pytest.mark.asyncio
async def test_different_sessions_do_not_block_each_other(monkeypatch):
    slow_shell = FakeShell(hangs={"sleep 999"})
    fast_shell = FakeShell(results={"echo x": ("x", 0)})
    shells = {"pty-slow": slow_shell, "pty-fast": fast_shell}

    class _Manager:
        def get_session(self, pty_id):
            return shells[pty_id]

    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", _Manager())
    executor = CommandExecutor()

    hung = asyncio.ensure_future(executor.execute_in_pty(_session("s-slow", "pty-slow"), "sleep 999", timeout=30.0))
    await _until(lambda: _typed(slow_shell, "sleep 999"))
    result = await asyncio.wait_for(executor.execute_in_pty(_session("s-fast", "pty-fast"), "echo x"), 5)

    assert result["status"] == "success"
    hung.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hung


def test_closing_a_session_forgets_its_lock():
    executor = CommandExecutor()
    lock = executor._exec_lock("s-1")
    assert executor._exec_lock("s-1") is lock

    executor.release_exec_lock("s-1")
    executor.release_exec_lock("s-1")  # closing twice is harmless

    assert "s-1" not in executor._exec_locks
