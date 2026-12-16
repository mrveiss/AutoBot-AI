# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A shell is never shared across workspace grants, and a hold closed elsewhere stops what it ran (#23221)."""

import uuid
from unittest.mock import MagicMock

import pytest

from llc.services.workspace_lease import WorkspaceHolderReleased
from services.agent_terminal import session_workspace, workspace_fence
from services.agent_terminal.workspace_fence import stop_holder_commands, tracked_run
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats

KEY = (uuid.UUID(COMPANY), "chat:conv-1")


def _manager():
    """A PTY manager that lists the shells it created, started where they were asked to start."""
    manager, shells = MagicMock(), {}
    manager.get_session.side_effect = shells.get
    manager.create_session.side_effect = lambda sid, **kw: shells.setdefault(
        sid, MagicMock(start_cwd=kw["initial_cwd"])
    )
    manager.close_session.side_effect = lambda sid: shells.pop(sid, None)
    return manager


def _grants(first, second):
    session_workspace._generations[(KEY, "agent:a")] = first
    session_workspace._generations[(KEY, "agent:b")] = second


def test_a_shell_of_an_older_grant_is_replaced_and_the_old_holders_fence_leaves_the_new_one_alone():
    manager = _manager()
    _grants(1, 2)
    old = session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:a")

    new = session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:b")
    stop_holder_commands("agent:a")

    assert new is not old and manager.get_session("conv-1") is new
    new.send_signal.assert_not_called()
    new.cleanup.assert_not_called()


def test_a_shell_of_the_same_grant_is_still_shared_by_its_holders():
    manager = _manager()
    _grants(2, 2)
    first = session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:a")

    assert session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:b") is first
    manager.create_session.assert_called_once()


@pytest.mark.asyncio
async def test_a_hold_closed_elsewhere_stops_the_shell_the_holder_still_runs_at_its_next_command(leasing):
    plain = leasing.taken.side_effect
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    manager = _manager()
    shell = session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")

    def _closed_then_free(*args, **kwargs):
        if kwargs.get("renew_only"):
            raise WorkspaceHolderReleased("closed elsewhere")
        return plain(*args, **kwargs)

    leasing.taken.side_effect = _closed_then_free

    assert await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    shell.send_signal.assert_called_once()
    manager.close_session.assert_called_once_with("conv-1")
    assert "agent:s-1" not in workspace_fence._shells


def test_stopping_a_holder_with_no_event_loop_stops_its_shells_without_error():
    """``stop_holder_commands`` reads the running task to exempt it; a caller with no loop has none to exempt."""
    manager = _manager()
    shell = session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:a")

    assert stop_holder_commands("agent:a") == 1

    shell.send_signal.assert_called_once()
    assert workspace_fence._current_task() is None


def test_a_tracked_run_with_no_event_loop_registers_nothing_and_does_not_raise():
    with tracked_run("h"):
        pass

    assert "h" not in workspace_fence._runs
