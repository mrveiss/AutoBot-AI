# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A holder of an earlier grant of the session workspace is refused, and what it still runs is stopped (#23221)."""

import asyncio
import signal
import time
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from agents.overseer import step_executor_agent as overseer_module
from agents.overseer.step_executor_agent import StepExecutorAgent
from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalManager, TerminalWebSocket
from api.terminal_workspace import message_submits_line, text_submits_line
from autobot_shared.eventually import eventually
from llc.services.workspace_lease import WorkspaceFenced, WorkspaceHolderReleased
from services import pty_process_group, simple_pty
from services.agent_terminal import session_workspace, workspace_fence
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import REFUSAL_KEY, AgentTerminalSession
from services.agent_terminal.session_workspace import WorkspaceUnavailable, granted_generation
from services.agent_terminal.workspace_fence import CHAT_NOT_YOURS, FENCED_REFUSAL, stop_holder_commands, tracked_run
from services.command_approval_manager import AgentRole
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats
from testkit.fake_proc import fake_proc

EXCEPTION_DETAIL = "generation 1 vs 2 at /srv/internal/path"


def _granted_at(leasing, generation):
    """Every take answers with a lease at *generation*; returns the original taker, for ``_fence_renewals``."""
    real = leasing.taken.side_effect

    def _take(*args, **kwargs):
        lease = real(*args, **kwargs)
        lease.generation = generation
        return lease

    leasing.taken.side_effect = _take
    return _take


def _fence_renewals(leasing, plain):
    """From now on a confirm carrying a generation is refused as stale; a fresh take is answered as before."""

    def _take(*args, **kwargs):
        if kwargs.get("renew_only") and kwargs.get("generation") is not None:
            raise WorkspaceFenced(EXCEPTION_DETAIL)
        return plain(*args, **kwargs)

    leasing.taken.side_effect = _take


def _shell_manager():
    """A PTY manager whose ``get_session`` answers with the shell ``create_session`` made, as the real one does.

    The fence closes a shell only while its id still names the instance the holder started, so a manager that forgets
    the shell it just created would make every fence look like a shell already replaced by another holder's.
    """
    manager, shells = MagicMock(), {}
    manager.get_session.side_effect = shells.get

    def _create(pty_session_id, **_kwargs):
        shells[pty_session_id] = MagicMock(start_cwd=_kwargs.get("initial_cwd"))
        return shells[pty_session_id]

    manager.create_session.side_effect = _create
    manager.close_session.side_effect = lambda sid: shells.pop(sid, None)
    return manager


async def _first_command(leasing, holder="agent:s-1", generation=5):
    plain = _granted_at(leasing, generation)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, holder)
    return plain


# --- the generation is kept per holder and carried on the confirm ----------------------------------------------


@pytest.mark.asyncio
async def test_the_generation_a_holder_was_granted_is_kept_and_carried_on_its_next_confirm(leasing):
    await _first_command(leasing, generation=5)

    assert granted_generation("chat:conv-1", "agent:s-1") == 5
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["generation"] == 5 and kwargs["renew_only"] is True
    assert granted_generation("chat:conv-1", "other") is None


@pytest.mark.asyncio
async def test_two_holders_of_one_chat_keep_their_own_generations(leasing):
    _granted_at(leasing, 2)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    _granted_at(leasing, 3)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "shell:p-1")

    assert granted_generation("chat:conv-1", "agent:s-1") == 2
    assert granted_generation("chat:conv-1", "shell:p-1") == 3


@pytest.mark.asyncio
async def test_a_released_holder_keeps_no_generation(leasing):
    await _first_command(leasing)

    await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")

    assert granted_generation("chat:conv-1", "agent:s-1") is None


# --- after a fence: this command refused with the fixed text, the next one rejoins ----------------------------


@pytest.mark.asyncio
async def test_a_fenced_command_is_refused_with_the_fixed_message_and_never_the_exception_text(leasing):
    plain = await _first_command(leasing)
    _fence_renewals(leasing, plain)

    with pytest.raises(WorkspaceUnavailable) as refused:
        await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    assert str(refused.value) == FENCED_REFUSAL == "the session workspace was reassigned; retry to rejoin it"
    assert EXCEPTION_DETAIL not in str(refused.value) and "/srv" not in str(refused.value)


@pytest.mark.asyncio
async def test_the_command_after_a_fence_takes_the_workspace_afresh_and_runs(leasing):
    plain = await _first_command(leasing)
    _fence_renewals(leasing, plain)
    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    assert granted_generation("chat:conv-1", "agent:s-1") is None

    _granted_at(leasing, 6)
    directory = await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    assert directory and leasing.taken.await_args.kwargs["renew_only"] is False
    assert granted_generation("chat:conv-1", "agent:s-1") == 6


@pytest.mark.asyncio
async def test_a_hold_closed_elsewhere_is_simply_taken_again_at_the_next_command(leasing):
    plain = await _first_command(leasing)

    def _closed_then_free(*args, **kwargs):
        if kwargs.get("renew_only"):
            raise WorkspaceHolderReleased("closed elsewhere")
        return plain(*args, **kwargs)

    leasing.taken.side_effect = _closed_then_free

    assert await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")


# --- the stalled-command kill ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_beat_closes_the_shells_of_a_holder_it_finds_fenced(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    plain = await _first_command(leasing)
    manager = _shell_manager()
    session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")
    beat = session_workspace._heartbeats[(uuid.UUID(COMPANY), "chat:conv-1")]
    _fence_renewals(leasing, plain)

    await asyncio.wait_for(beat, 5)  # the beat ends with its last holder

    manager.close_session.assert_called_with("conv-1")
    assert granted_generation("chat:conv-1", "agent:s-1") is None
    assert "agent:s-1" not in workspace_fence._shells


@pytest.mark.asyncio
async def test_the_beat_also_stops_the_shells_of_a_holder_released_on_another_worker(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await _first_command(leasing)
    manager = _shell_manager()
    session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")
    beat = session_workspace._heartbeats[(uuid.UUID(COMPANY), "chat:conv-1")]
    leasing.taken.side_effect = WorkspaceHolderReleased("closed elsewhere")

    await asyncio.wait_for(beat, 5)

    manager.close_session.assert_called_with("conv-1")


@pytest.mark.asyncio
async def test_a_running_subprocess_of_a_fenced_holder_is_cancelled():
    async def _run():
        with tracked_run("overseer:x"):
            await asyncio.sleep(60)

    task = asyncio.ensure_future(_run())
    await eventually(lambda: "overseer:x" in workspace_fence._runs)

    assert stop_holder_commands("overseer:x") == 1
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "overseer:x" not in workspace_fence._runs


@pytest.mark.asyncio
async def test_a_finished_run_leaves_nothing_to_stop():
    with tracked_run("h"):
        pass

    assert stop_holder_commands("h") == 0


@pytest.mark.asyncio
async def test_a_holder_closing_cleanly_forgets_its_shell_without_closing_it(leasing):
    await _first_command(leasing)
    manager = _shell_manager()
    session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")

    await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")

    assert "agent:s-1" not in workspace_fence._shells
    manager.close_session.assert_not_called()


# --- the gated paths -------------------------------------------------------------------------------------------


def _terminal(conversation_id="conv-1"):
    terminal = TerminalWebSocket(
        MagicMock(),
        "t-1",
        SecurityLevel.STANDARD,
        conversation_id=conversation_id,
        owner=ALICE,
        org_id=COMPANY,
        principal_id="p-alice",
    )
    terminal.chat_history_manager = Chats(COMPANY)
    terminal.send_message = AsyncMock()
    return terminal


def test_only_input_that_ends_a_line_is_unthrottled():
    assert text_submits_line("ls\r") and text_submits_line("ls\n") and not text_submits_line("l")
    assert text_submits_line("\x0f"), "Ctrl+O (operate-and-get-next) makes bash accept the buffered line"
    assert message_submits_line({"type": "input", "text": "ls\r"})
    assert message_submits_line({"type": "terminal_stdin", "content": "yes\n"})
    assert not message_submits_line({"type": "input", "text": "l"}) and not message_submits_line({"type": "input"})


@pytest.mark.asyncio
async def test_terminal_input_that_submits_a_line_confirms_every_time_a_keystroke_does_not(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    started = leasing.taken.await_count
    terminal._last_renewal = time.monotonic()  # a renewal just happened

    assert await terminal._renew_workspace(False) is True
    assert leasing.taken.await_count == started, "a keystroke inside the interval costs no round trip"
    assert await terminal._renew_workspace(True) is True
    assert leasing.taken.await_count == started + 1, "a submitted line is confirmed unthrottled"


@pytest.mark.asyncio
async def test_a_terminal_line_from_a_fenced_holder_is_refused_with_the_fixed_text_and_not_written(
    leasing, pty_manager
):
    terminal = _terminal()
    plain = _granted_at(leasing, 1)
    await terminal._init_pty_process()
    _fence_renewals(leasing, plain)
    terminal._last_renewal = time.monotonic()

    await terminal.handle_message({"type": "input", "text": "rm -rf x\r"})

    sent = terminal.send_message.await_args.args[0]
    assert sent == {"type": "error", "content": f"command not run: {FENCED_REFUSAL}"}
    terminal.pty_process.write_input.assert_not_called()


@pytest.mark.asyncio
async def test_rest_terminal_input_is_gated_like_the_socket(leasing, pty_manager):
    terminal = _terminal()
    plain = _granted_at(leasing, 1)
    await terminal._init_pty_process()
    manager = TerminalManager()
    manager.active_connections["t-1"] = terminal
    _fence_renewals(leasing, plain)
    terminal._last_renewal = time.monotonic()

    with pytest.raises(HTTPException):
        await manager.send_input("t-1", "ls\n")
    terminal.pty_process.write_input.assert_not_called()

    assert await manager.send_input("t-1", "l") is True, "a keystroke inside the interval keeps the throttle"
    terminal.pty_process.write_input.assert_called_once_with("l")


def _agent_session():
    return AgentTerminalSession(
        session_id="s-1",
        agent_id="a",
        agent_role=AgentRole.CHAT_AGENT,
        pty_session_id="conv-1",
        conversation_id="conv-1",
        owner=ALICE,
        metadata={},
    )


@pytest.mark.asyncio
async def test_an_agent_terminal_command_from_a_fenced_holder_is_refused_and_starts_no_shell(leasing, pty_manager):
    executor = CommandExecutor(chat_history_manager=Chats(COMPANY))
    plain = _granted_at(leasing, 1)
    session = _agent_session()
    assert await executor._live_pty(session) is not None
    pty_manager.create_session.reset_mock()
    _fence_renewals(leasing, plain)

    assert await executor._live_pty(session) is None

    assert session.metadata[REFUSAL_KEY] == f"command not run: {FENCED_REFUSAL}"
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_an_overseer_step_from_a_fenced_holder_runs_nothing(leasing, pty_manager, monkeypatch):
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", False)
    ran = MagicMock()
    monkeypatch.setattr(overseer_module, "execute_shell_command_streaming", ran)
    executor = StepExecutorAgent(
        "conv-1", explanation_service=MagicMock(), chat_history_manager=Chats(COMPANY), caller=ALICE
    )
    plain = _granted_at(leasing, 1)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, executor.workspace_holder)
    _fence_renewals(leasing, plain)

    chunks = [chunk async for chunk in executor._execute_command_streaming("touch x")]

    assert chunks[-1].chunk_type == "error" and chunks[-1].content == f"command not run: {FENCED_REFUSAL}"
    ran.assert_not_called()


@pytest.mark.asyncio
async def test_restored_history_is_not_typed_into_the_shell_of_a_fenced_holder(leasing, pty_manager):
    executor = CommandExecutor(chat_history_manager=Chats(COMPANY))
    plain = _granted_at(leasing, 1)
    session = _agent_session()
    pty = await executor._live_pty(session)
    _fence_renewals(leasing, plain)

    assert await executor.write_restored_history(session, ["header", "entry", "footer"]) is False
    pty.write_input.assert_not_called()
    pty.output_queue.put.assert_not_called()


@pytest.mark.asyncio
async def test_restored_history_is_shown_on_the_existing_shell_of_a_current_holder_never_typed(
    leasing, pty_manager, monkeypatch
):
    executor = CommandExecutor(chat_history_manager=Chats(COMPANY))
    _granted_at(leasing, 1)
    session = _agent_session()
    pty = await executor._live_pty(session)
    pty_manager.get_session.return_value = pty
    monkeypatch.setattr(simple_pty, "simple_pty_manager", pty_manager)

    assert await executor.write_restored_history(session, ["header", "entry", "footer"]) is True
    assert [call.args[0] for call in pty.output_queue.put.call_args_list] == [
        ("output", "header"),
        ("output", "entry"),
        ("output", "footer"),
    ]
    pty.write_input.assert_not_called()  # typed text would be run by the shell
    assert leasing.taken.await_args.kwargs["renew_only"] is True, "a confirm, never a take"


@pytest.mark.asyncio
async def test_restored_history_creates_neither_a_lease_nor_a_shell(leasing, pty_manager):
    executor = CommandExecutor(chat_history_manager=Chats(COMPANY))

    assert await executor.write_restored_history(_agent_session(), ["header"]) is False

    leasing.taken.assert_not_awaited()
    pty_manager.create_session.assert_not_called()


# --- a fence at command start stops the stale commands ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_fence_at_command_start_stops_the_stale_shell_and_runs_and_the_next_command_starts_clean(leasing):
    plain = await _first_command(leasing)
    manager = _shell_manager()
    session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")

    async def _stale_run():
        with tracked_run("agent:s-1"):
            await asyncio.sleep(60)

    run = asyncio.ensure_future(_stale_run())
    await eventually(lambda: "agent:s-1" in workspace_fence._runs)
    _fence_renewals(leasing, plain)

    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    manager.close_session.assert_called_with("conv-1")
    assert "agent:s-1" not in workspace_fence._shells and "agent:s-1" not in workspace_fence._runs
    with pytest.raises(asyncio.CancelledError):
        await run
    assert "agent:s-1" not in session_workspace._holders.get((uuid.UUID(COMPANY), "chat:conv-1"), set())

    _granted_at(leasing, 6)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    session_workspace.shell_in_workspace("conv-1", "/ws", manager, "agent:s-1")
    assert manager.create_session.call_count == 2, "the retake starts a NEW shell, the stale one was closed"


# --- the group kill is guarded -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_shell_that_is_not_alive_is_still_swept_for_its_jobs_but_never_warned_about(monkeypatch):
    """The leader is gone but its jobs may live: the sweep goes to the group recorded at spawn, which signals only
    verified members (``ShellGroup.send``, covered in ``workspace_fence_proc_23221_test``) and returns False when there
    are none. A dead shell with nothing left is the normal case, so that is not a warning.
    """
    pty = MagicMock()
    pty.is_alive.return_value = False
    pty.send_signal.return_value = False
    manager = MagicMock()
    manager.get_session.return_value = pty
    logged = MagicMock()
    monkeypatch.setattr(workspace_fence, "logger", logged)
    workspace_fence.bind_shell("h", "dead", manager)

    stop_holder_commands("h")

    pty.send_signal.assert_called_once_with(signal.SIGKILL, whole_session=True)
    assert not [c for c in logged.warning.call_args_list if c.args[0].startswith("Could not signal")]
    manager.close_session.assert_called_once_with("dead")


@pytest.mark.asyncio
async def test_a_failed_group_signal_is_logged_by_session_and_the_shell_is_still_closed(monkeypatch):
    pty = MagicMock()
    pty.send_signal.return_value = False
    manager = MagicMock()
    manager.get_session.return_value = pty
    logged = MagicMock()
    monkeypatch.setattr(workspace_fence, "logger", logged)
    workspace_fence.bind_shell("h", "sess-9", manager)

    stop_holder_commands("h")

    # the failed signal is its own warning, naming the shell; the stop summary that follows it is another
    signal_warnings = [c.args[1:] for c in logged.warning.call_args_list if c.args[0].startswith("Could not signal")]
    assert signal_warnings == [("sess-9",)]
    manager.close_session.assert_called_once_with("sess-9")


def _spawned(monkeypatch, pid=4242):
    """A ``SimplePTY`` whose bash spawn is a mock over a fake process table: nothing real is started or looked up."""
    popen = MagicMock()
    popen.return_value.pid = pid
    fake_proc(monkeypatch, {pid: (pid, pid, 1000)})
    monkeypatch.setattr(simple_pty.subprocess, "Popen", popen)
    monkeypatch.setattr(simple_pty.os, "close", MagicMock())
    shell = simple_pty.SimplePTY("s")
    shell._spawn_bash_process(5, {}, "/ws")
    return shell, popen


def test_the_shell_is_spawned_as_its_own_session_leader(monkeypatch):
    _, popen = _spawned(monkeypatch)

    assert popen.call_args.kwargs["preexec_fn"] is simple_pty.os.setsid


def test_send_signal_signals_the_group_recorded_at_spawn(monkeypatch):
    shell, popen = _spawned(monkeypatch)
    popen.return_value.poll.return_value = None  # a live leader: signalled without a /proc look-up
    killpg = MagicMock()
    monkeypatch.setattr(simple_pty.os, "getpgrp", lambda: 1)
    monkeypatch.setattr(simple_pty.os, "killpg", killpg)

    assert shell.send_signal(signal.SIGKILL) is True
    killpg.assert_called_once_with(4242, signal.SIGKILL)


def test_send_signal_refuses_the_backends_own_process_group(monkeypatch):
    shell, popen = _spawned(monkeypatch, pid=77)
    popen.return_value.poll.return_value = None
    killpg, logged = MagicMock(), MagicMock()
    monkeypatch.setattr(simple_pty.os, "getpgrp", lambda: 77)
    monkeypatch.setattr(simple_pty.os, "killpg", killpg)
    monkeypatch.setattr(pty_process_group, "logger", logged)

    assert shell.send_signal(signal.SIGKILL) is False
    killpg.assert_not_called()
    logged.error.assert_called_once()


@pytest.mark.asyncio
async def test_a_fenced_holders_whole_process_group_is_signalled_before_its_shell_is_closed():
    """``SimplePTY.send_signal`` is ``os.killpg`` on the shell's own group (spawned with ``setsid``): children die too."""
    pty = MagicMock()
    manager = MagicMock()
    manager.get_session.return_value = pty
    order = []
    pty.send_signal.side_effect = lambda sig, whole_session=False: order.append(("signal", sig))
    manager.close_session.side_effect = lambda sid: order.append(("close", sid))
    workspace_fence.bind_shell("agent:s-1", "conv-1", manager)

    assert stop_holder_commands("agent:s-1") == 1

    assert order == [("signal", signal.SIGKILL), ("close", "conv-1")]


@pytest.mark.asyncio
async def test_a_shell_already_gone_is_just_closed_with_no_signal_sent():
    manager = MagicMock()
    manager.get_session.return_value = None
    workspace_fence.bind_shell("h", "gone", manager)

    stop_holder_commands("h")

    manager.close_session.assert_called_once_with("gone")


@pytest.mark.asyncio
async def test_rest_input_from_a_fenced_holder_answers_409_with_the_fixed_message(leasing, pty_manager):
    terminal = _terminal()
    plain = _granted_at(leasing, 1)
    await terminal._init_pty_process()
    manager = TerminalManager()
    manager.active_connections["t-1"] = terminal
    _fence_renewals(leasing, plain)
    terminal._last_renewal = time.monotonic()

    with pytest.raises(HTTPException) as refused:
        await manager.send_input("t-1", "ls\n")

    assert refused.value.status_code == 409 and refused.value.detail == FENCED_REFUSAL
    assert EXCEPTION_DETAIL not in str(refused.value.detail)
    terminal.pty_process.write_input.assert_not_called()


@pytest.mark.asyncio
async def test_rest_input_of_a_chat_no_longer_the_callers_is_a_409_with_the_fixed_not_yours_text(leasing, pty_manager):
    terminal = _terminal()
    await terminal._init_pty_process()
    terminal.chat_history_manager = Chats(COMPANY, owner="bob")  # no longer the chat's owner
    terminal._last_renewal = time.monotonic()
    manager = TerminalManager()
    manager.active_connections["t-1"] = terminal

    with pytest.raises(HTTPException) as refused:
        await manager.send_input("t-1", "ls\n")

    assert refused.value.status_code == 409 and refused.value.detail == CHAT_NOT_YOURS
