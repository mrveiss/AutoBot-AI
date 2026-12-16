# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Review follow-ups of the workspace fence (#23221): rejoining after a fence, the last gate, the shell's identity."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalManager, TerminalWebSocket
from llc.services.workspace_lease import WorkspaceFenced
from services.agent_terminal import workspace_fence
from services.agent_terminal.workspace_fence import stop_holder_commands
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats


def _terminal():
    terminal = TerminalWebSocket(
        MagicMock(),
        "t-1",
        SecurityLevel.STANDARD,
        conversation_id="conv-1",
        owner=ALICE,
        org_id=COMPANY,
        principal_id="p-alice",
    )
    terminal.chat_history_manager = Chats(COMPANY)
    terminal.send_message = AsyncMock()
    return terminal


def _fence_from_now_on(leasing):
    """A confirm carrying a generation is refused as stale; a take with none is answered as before."""
    plain = leasing.taken.side_effect

    def _take(*args, **kwargs):
        if kwargs.get("renew_only") and kwargs.get("generation") is not None:
            raise WorkspaceFenced("stale")
        return plain(*args, **kwargs)

    leasing.taken.side_effect = _take


@pytest.mark.asyncio
async def test_a_fenced_holder_that_rejoins_gets_a_new_shell(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    dead = terminal.pty_process
    dead.is_alive.return_value = False  # the fence closed it
    fresh = MagicMock()
    pty_manager.create_session.return_value = fresh

    assert await terminal._renew_workspace(True) is True

    assert terminal.pty_process is fresh
    await asyncio.sleep(0)  # the output reader was started again for the new shell
    assert terminal.pty_output_task is not None


@pytest.mark.asyncio
async def test_a_failed_rejoin_keeps_the_old_handle_so_the_next_input_retries(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    dead = terminal.pty_process
    dead.is_alive.return_value = False
    pty_manager.create_session.return_value = None

    assert await terminal._renew_workspace(True) is False
    assert terminal.pty_process is dead, "a failed start must not leave the terminal with no shell to retry on"

    fresh = MagicMock()
    pty_manager.create_session.return_value = fresh
    assert await terminal._renew_workspace(True) is True
    assert terminal.pty_process is fresh


@pytest.mark.asyncio
async def test_the_last_gate_refuses_a_line_whose_grant_was_lost_after_the_first_check(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    _fence_from_now_on(leasing)

    assert await terminal.send_confirmed_line("rm -rf x\r") is False

    terminal.pty_process.write_input.assert_not_called()


@pytest.mark.asyncio
async def test_the_last_gate_writes_the_line_while_the_grant_stands(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    terminal.pty_process.write_input.return_value = True

    assert await terminal.send_confirmed_line("ls\r") is True

    terminal.pty_process.write_input.assert_called_once_with("ls\r")


@pytest.mark.asyncio
async def test_a_fence_stops_only_the_shell_instance_its_holder_started():
    """Agent sessions of one conversation share a PTY id: the id now names another holder's shell, so it is left."""
    # stop_holder_commands reads asyncio.current_task(): its callers are all coroutines, so it runs on a loop
    stale, current = MagicMock(), MagicMock()
    manager = MagicMock()
    manager.get_session.return_value = current
    workspace_fence.bind_shell("stale-holder", "conv-1", manager, stale)

    stop_holder_commands("stale-holder")

    current.send_signal.assert_not_called()
    manager.close_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_fence_still_closes_the_shell_instance_it_started():
    # stop_holder_commands reads asyncio.current_task(): its callers are all coroutines, so it runs on a loop
    pty = MagicMock()
    manager = MagicMock()
    manager.get_session.return_value = pty
    workspace_fence.bind_shell("holder", "conv-1", manager, pty)

    stop_holder_commands("holder")

    manager.close_session.assert_called_once_with("conv-1")


@pytest.mark.asyncio
async def test_rest_input_that_submits_a_line_is_refused_when_the_lease_was_revoked(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    manager = TerminalManager()
    manager.active_connections["t-1"] = terminal
    _fence_from_now_on(leasing)

    with pytest.raises(HTTPException) as refused:
        await terminal.send_gated_input("rm -rf x\n")

    assert refused.value.status_code == 409
    terminal.pty_process.write_input.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_write_makes_the_last_gate_false_and_the_line_is_logged_refused(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    terminal.pty_process.write_input.return_value = False
    terminal._chat = MagicMock(save_command_to_chat=AsyncMock())
    terminal._should_block_command = AsyncMock(return_value=False)
    terminal._log_command_to_terminal_logger = AsyncMock()

    assert await terminal.send_confirmed_line("ls\r") is False
    assert await terminal._handle_complete_command("ls", "ls\r") is True

    assert terminal._log_command_to_terminal_logger.await_args_list[-1].args == ("ls", "refused")


def test_ctrl_o_ends_the_buffered_command_like_enter_does():
    assert TerminalWebSocket.first_submitted_line("ls -l\x0f") == "ls -l"
    assert TerminalWebSocket.first_submitted_line(" ls\r\nx") == "ls"


def test_public_detail_is_a_whitelist_fixed_reasons_pass_and_anything_else_is_generic():
    from services.agent_terminal.session_workspace import GENERIC_REFUSAL, WorkspaceUnavailable
    from services.agent_terminal.workspace_fence import CLIENT_REFUSALS

    for reason in CLIENT_REFUSALS:
        assert WorkspaceUnavailable(reason).public_detail == reason
    assert WorkspaceUnavailable("the session workspace of chat:x is leased to /srv/y").public_detail == GENERIC_REFUSAL
