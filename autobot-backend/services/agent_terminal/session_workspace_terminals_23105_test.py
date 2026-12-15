# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user terminal and the overseer run in the chat's or the user's own leased workspace (#23105)."""

import asyncio
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.overseer import step_executor_agent as overseer_module
from agents.overseer.step_executor_agent import StepExecutorAgent
from agents.overseer.types import AgentTask, OverseerStepStatus
from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalWebSocket
from constants.path_constants import PATH
from services.agent_terminal import session_workspace
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats

# --- the user terminal -------------------------------------------------------------------------------------------


def _terminal(chats=None, conversation_id=None, owner=ALICE, org_id=COMPANY, principal_id="p-alice"):
    terminal = TerminalWebSocket(
        MagicMock(),
        "t-1",
        SecurityLevel.STANDARD,
        conversation_id=conversation_id,
        owner=owner,
        org_id=org_id,
        principal_id=principal_id,
    )
    terminal.chat_history_manager = chats
    terminal.send_message = AsyncMock()
    return terminal


@pytest.mark.asyncio
async def test_the_user_terminal_of_a_chat_starts_in_the_chats_workspace(leasing, pty_manager):
    terminal = _terminal(Chats(COMPANY), conversation_id="conv-1")

    await terminal._init_pty_process()

    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert Path(cwd).is_relative_to(leasing.root / COMPANY) and terminal._get_session_cwd() == cwd
    assert leasing.taken.await_args.kwargs["owner"] == "chat:conv-1"


@pytest.mark.asyncio
async def test_a_user_terminal_for_a_chat_the_user_does_not_own_has_no_shell(leasing, pty_manager):
    terminal = _terminal(Chats(COMPANY, owner="bob"), conversation_id="conv-1")

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_tools_terminal_with_no_chat_leases_the_authenticated_users_own_workspace(leasing, pty_manager):
    terminal = _terminal(None, conversation_id=None)

    await terminal._init_pty_process()

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["owner"] == "user:p-alice" and kwargs["company_id"] == uuid.UUID(COMPANY)
    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert Path(cwd).is_relative_to(leasing.root) and not Path(cwd).is_relative_to(
        Path(str(PATH.PROJECT_ROOT)).resolve()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("principal_id, org_id", [(None, COMPANY), ("p-alice", None), ("p-alice", "not-a-uuid")])
async def test_a_terminal_without_an_authenticated_user_and_organization_has_no_shell(
    leasing, pty_manager, principal_id, org_id
):
    terminal = _terminal(None, principal_id=principal_id, org_id=org_id)

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()
    assert terminal.pty_process is None and terminal._get_session_cwd() is None


@pytest.mark.asyncio
async def test_a_completion_names_only_the_sessions_workspace_never_a_client_directory(leasing, pty_manager):
    terminal = _terminal(Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()
    terminal._completion_service.get_completions = AsyncMock(
        return_value=MagicMock(completions=[], prefix="", common_prefix="")
    )

    await terminal._handle_tab_completion({"text": "ls ", "cursor": 3, "cwd": "/etc"})

    assert terminal._completion_service.get_completions.await_args.args[2] == terminal.workspace_dir


@pytest.mark.asyncio
async def test_a_completion_with_no_workspace_completes_nothing(leasing, pty_manager):
    terminal = _terminal(None, principal_id=None)
    terminal._completion_service.get_completions = AsyncMock()

    await terminal._handle_tab_completion({"text": "ls ", "cursor": 3, "cwd": "/etc"})

    terminal._completion_service.get_completions.assert_not_awaited()


@pytest.mark.asyncio
async def test_input_renews_the_workspace_lease_and_a_lost_chat_refuses_it(leasing, pty_manager):
    terminal = _terminal(Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()
    started = leasing.taken.await_count  # the startup acquisition
    terminal._last_renewal = -1e9

    assert await terminal._renew_workspace() is True
    assert leasing.taken.await_count == started + 1
    assert await terminal._renew_workspace() is True and leasing.taken.await_count == started + 1, "throttled"

    terminal.chat_history_manager = Chats(COMPANY, owner="bob")
    terminal._last_renewal = -1e9
    assert await terminal._renew_workspace() is False
    terminal.send_message.assert_awaited()


@pytest.mark.asyncio
async def test_a_terminal_with_no_shell_does_not_renew_a_lease(leasing, pty_manager):
    pty_manager.create_session.return_value = None
    terminal = _terminal(Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()
    taken = leasing.taken.await_count
    terminal._last_renewal = -1e9

    assert await terminal._renew_workspace() is False
    assert leasing.taken.await_count == taken
    assert leasing.released.await_args.args[2] == terminal.workspace_holder, "the failed start let go of its hold"


@pytest.mark.asyncio
async def test_a_renamed_user_keeps_the_same_workspace_and_a_new_user_with_the_old_name_gets_another(
    leasing, pty_manager
):
    before = _terminal(None, owner="alice", principal_id="p-1")
    await before._init_pty_process()
    renamed = _terminal(None, owner="alice-renamed", principal_id="p-1")
    await renamed._init_pty_process()
    inheritor = _terminal(None, owner="alice", principal_id="p-2")
    await inheritor._init_pty_process()

    assert renamed.workspace_dir == before.workspace_dir
    assert inheritor.workspace_dir != before.workspace_dir


@pytest.mark.asyncio
async def test_cleaning_up_a_terminal_releases_the_workspace_once_it_is_the_last_user(leasing, pty_manager):
    terminal = _terminal(Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()

    await terminal._release_workspace()

    assert leasing.released.await_args.args[1:3] == ("chat:conv-1", terminal.workspace_holder)


@pytest.mark.asyncio
async def test_two_connections_of_one_terminal_session_hold_the_workspace_under_separate_holders(leasing, pty_manager):
    first = _terminal(Chats(COMPANY), conversation_id="conv-1")
    second = _terminal(Chats(COMPANY), conversation_id="conv-1")

    held = first.workspace_holder
    assert held != second.workspace_holder
    assert first.workspace_holder == held, "stable for the life of one connection"
    assert first.workspace_holder.startswith("terminal:t-1:")


@pytest.mark.asyncio
async def test_a_release_cancelled_mid_flight_is_kept_pending_and_the_cancel_propagates(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)  # the retry's wait, not the 60 s default
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    leasing.released.side_effect = asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")
    assert session_workspace._pending_release == {(uuid.UUID(COMPANY), "chat:conv-1"): {"agent:s-1"}}

    leasing.released.side_effect = None
    key = (uuid.UUID(COMPANY), "chat:conv-1")
    retry = session_workspace._retries[key]
    await asyncio.wait_for(retry, 5)
    assert retry.done() and not retry.cancelled()  # it finished because the release landed, not by a timeout
    assert leasing.released.await_count == 2  # the cancelled attempt, then exactly one successful retry
    assert key not in session_workspace._pending_release and key not in session_workspace._retries


# --- the overseer ------------------------------------------------------------------------------------------------


def _overseer(chats, caller=ALICE):
    return StepExecutorAgent("conv-1", explanation_service=MagicMock(), chat_history_manager=chats, caller=caller)


@pytest.mark.asyncio
async def test_the_overseer_without_a_pty_runs_its_subprocess_in_the_workspace_never_the_process_cwd(
    leasing, pty_manager, monkeypatch
):
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", False)
    seen = {}

    async def _stream(command, cwd=None, **kwargs):
        seen["cwd"] = cwd
        return
        yield  # pragma: no cover -- an empty async generator

    monkeypatch.setattr(overseer_module, "execute_shell_command_streaming", _stream)
    executor = _overseer(Chats(COMPANY))

    [chunk async for chunk in executor._execute_command_streaming("touch x")]

    assert seen["cwd"] and Path(seen["cwd"]).is_relative_to(leasing.root / COMPANY)


@pytest.mark.asyncio
@pytest.mark.parametrize("chats, caller", [(Chats(None), ALICE), (Chats(COMPANY, "bob"), ALICE)])
async def test_the_overseer_refuses_without_a_company_or_ownership_and_runs_nothing(
    leasing, pty_manager, monkeypatch, chats, caller
):
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", False)
    ran = MagicMock()
    monkeypatch.setattr(overseer_module, "execute_shell_command_streaming", ran)

    chunks = [chunk async for chunk in _overseer(chats, caller)._execute_command_streaming("touch x")]

    assert chunks[-1].chunk_type == "error" and chunks[-1].content.startswith("command not run: ")
    ran.assert_not_called()
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_the_overseer_starts_its_shell_in_the_chats_workspace(leasing, pty_manager, monkeypatch):
    monkeypatch.setattr(overseer_module, "simple_pty_manager", pty_manager)
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", True)
    executor = _overseer(Chats(COMPANY))
    workspace = await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "x")

    executor._live_pty(workspace)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == workspace


@pytest.mark.asyncio
async def test_two_overseer_sockets_on_one_chat_hold_the_workspace_under_distinct_holders():
    first, second = StepExecutorAgent("conv-1", caller=ALICE), StepExecutorAgent("conv-1", caller=ALICE)

    assert first.workspace_holder != second.workspace_holder
    assert first.workspace_holder.startswith("overseer:conv-1:")


@pytest.mark.asyncio
async def test_an_overseer_step_refused_a_workspace_is_a_failed_step_not_a_completed_one(leasing, pty_manager):
    executor = _overseer(Chats(None))
    task = AgentTask(task_id="t", step_number=1, total_steps=1, description="d", command="touch x")

    results = [item async for item in executor.execute_step(task)]

    assert results[-1].status == OverseerStepStatus.FAILED
    assert results[-1].error.startswith("command not run: ")
