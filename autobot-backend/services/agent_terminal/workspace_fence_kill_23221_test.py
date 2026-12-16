# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fence kills the shell's whole process group, and only the shell instance its holder started (#23221)."""

import signal
from unittest.mock import MagicMock

import pytest

from services import simple_pty
from services.agent_terminal import workspace_fence
from services.agent_terminal.workspace_fence import stop_holder_commands


def _running_shell(monkeypatch, order):
    """A ``SimplePTY`` over a mocked, still-running bash that records the order of the group kill and the leader's."""
    popen = MagicMock()
    monkeypatch.setattr(simple_pty.subprocess, "Popen", popen)
    monkeypatch.setattr(simple_pty.os, "close", MagicMock())
    shell = simple_pty.SimplePTY("s")
    shell._spawn_bash_process(5, {}, "/ws")
    popen.return_value.pid = 4242
    popen.return_value.poll.return_value = None
    popen.return_value.terminate.side_effect = lambda: order.append("terminate")
    monkeypatch.setattr(simple_pty.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(simple_pty.os, "getpgrp", lambda: 1)
    monkeypatch.setattr(simple_pty.os, "killpg", lambda pgid, sig: order.append(("killpg", pgid, sig)))
    return shell


def test_cleanup_kills_the_process_group_before_it_terminates_the_leader(monkeypatch):
    order = []
    shell = _running_shell(monkeypatch, order)

    shell.cleanup()

    assert order == [("killpg", 4242, signal.SIGKILL), "terminate"]


def test_cleanup_leaves_the_group_of_an_already_exited_leader_alone(monkeypatch):
    order = []
    shell = _running_shell(monkeypatch, order)
    shell.process.poll.return_value = 0  # reaped: its pid may name something else now

    shell.cleanup()

    assert order == ["terminate"]


@pytest.mark.asyncio
async def test_a_shell_no_longer_listed_but_still_running_is_killed_by_its_own_handle():
    bound = MagicMock()
    bound.is_alive.return_value = True
    manager = MagicMock()
    manager.get_session.return_value = None
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    assert stop_holder_commands("h") == 1

    bound.send_signal.assert_called_once_with(signal.SIGKILL)
    manager.close_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_shell_no_longer_listed_and_already_dead_is_not_signalled():
    bound = MagicMock()
    bound.is_alive.return_value = False
    manager = MagicMock()
    manager.get_session.return_value = None
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    stop_holder_commands("h")

    bound.send_signal.assert_not_called()


@pytest.mark.asyncio
async def test_an_id_that_now_names_another_holders_shell_leaves_that_shell_and_the_stale_one_alone():
    stale, other = MagicMock(), MagicMock()
    stale.is_alive.return_value = other.is_alive.return_value = True
    manager = MagicMock()
    manager.get_session.return_value = other
    workspace_fence.bind_shell("h", "conv-1", manager, stale)

    stop_holder_commands("h")

    manager.close_session.assert_not_called()
    other.send_signal.assert_not_called()
    stale.send_signal.assert_not_called()
