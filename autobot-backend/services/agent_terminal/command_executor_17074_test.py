# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An agent command finishes when it finishes, and a timed-out one is never a success (#17074).

The executor used to poll chat history for ``sender == "terminal"`` while agent
output is saved as ``agent_terminal`` after the command returns, so every
command waited out its timeout. On timeout it SIGKILLed the PTY and then wrote
its exit-code marker, which recreated a blank shell and reported that shell's
``EXIT_CODE: 0``. These tests drive the executor against a shell that behaves
like the real one: each line it reads is echoed, run, and followed by the next
prompt, and a line typed ahead waits until the running command returns.
"""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

import services.simple_pty as simple_pty_module
from services.agent_terminal import command_executor as executor_module
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import TIMED_OUT_RETURN_CODE, TRUNCATED_NOTE, CommandExecutor
from services.agent_terminal.models import AgentTerminalSession
from services.agent_terminal.service import AgentTerminalService
from services.agent_terminal.session_workspace import WorkspaceUnavailable
from services.command_approval_manager import AgentRole
from tests.helpers._fake_pty_shell import WORKSPACE, FakeManager, FakeShell, bounded


class _CurrentManager:
    """Whatever manager the test has installed as ``simple_pty_manager`` NOW, read per call."""

    def __getattr__(self, name):
        return getattr(simple_pty_module.simple_pty_manager, name)


@pytest.fixture(autouse=True)
def _session_in_its_workspace(monkeypatch):
    """These tests are about the executor, not workspaces: the session resolves to the fake shell's workspace.

    Workspace resolution has its own tests (#23105: session_workspace_23105_test). A session with neither a chat nor
    an authenticated user is refused there on purpose, and production never builds one: every session comes from a
    chat (conversation id) or an authenticated request (principal id).
    """
    monkeypatch.setattr(executor_module, "session_workspace_dir", AsyncMock(return_value=WORKSPACE))
    monkeypatch.setattr(session_workspace, "simple_pty_manager", _CurrentManager())


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(executor_module.TimingConstants, "SERVICE_STARTUP_DELAY", 0)

    async def _run(shell, command, timeout=30.0):
        manager = FakeManager(shell)
        monkeypatch.setattr(simple_pty_module, "simple_pty_manager", manager)
        session = AgentTerminalSession(
            session_id="s-1", agent_id="agent-1", agent_role=AgentRole.CHAT_AGENT, pty_session_id="pty-1"
        )
        started = time.monotonic()
        result = await CommandExecutor().execute_in_pty(session, command, timeout=timeout)
        return result, manager, time.monotonic() - started

    return _run


@pytest.mark.asyncio
async def test_a_fast_command_returns_as_soon_as_it_finishes(run):
    shell = FakeShell(results={"ls": ("a.txt\r\nb.txt", 0)})

    result, _, elapsed = await run(shell, "ls", timeout=30.0)

    assert elapsed < 2.0, f"waited {elapsed:.2f}s for a command that had already finished"
    assert result == {"status": "success", "stdout": "a.txt\nb.txt", "stderr": "", "return_code": 0}


@pytest.mark.asyncio
async def test_the_exit_code_is_the_commands_own(run):
    result, _, _ = await run(FakeShell(results={"false": ("", 1)}), "false")

    assert (result["status"], result["return_code"]) == ("error", 1)


@pytest.mark.asyncio
async def test_output_already_on_screen_is_not_the_commands_output(run):
    shell = FakeShell(results={"pwd": ("/home/user", 0)}, history="earlier secret output\r\n")

    result, _, _ = await run(shell, "pwd")

    assert result["stdout"] == "/home/user"


@pytest.mark.asyncio
async def test_a_timed_out_command_is_reported_as_timed_out_never_as_success(run):
    """The negative control: the old path killed the shell, wrote its marker into a new one, and got 0."""
    shell = FakeShell(hangs={"sleep 999"})

    result, manager, _ = await run(shell, "sleep 999", timeout=0.3)

    assert result["status"] == "timeout"
    assert result["return_code"] == TIMED_OUT_RETURN_CODE != 0
    assert manager.closed == ["pty-1"], "the stuck command is still cancelled"
    assert manager.created == [], "no shell is recreated for a cancelled command"
    assert shell.writes[-1] == "\x03", "nothing is written to the PTY after the cancel"
    assert not any("__EXIT_CODE_" in write for write in shell.writes[1:])


@pytest.mark.asyncio
async def test_the_default_timeout_comes_from_the_environment_backed_constant(run, monkeypatch):
    monkeypatch.setattr(executor_module, "AGENT_COMMAND_TIMEOUT_S", 0.2)
    session_shell = FakeShell(hangs={"sleep 999"})
    manager = FakeManager(session_shell)
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", manager)
    session = AgentTerminalSession(
        session_id="s-1", agent_id="agent-1", agent_role=AgentRole.CHAT_AGENT, pty_session_id="pty-1"
    )

    result = await CommandExecutor().execute_in_pty(session, "sleep 999")

    assert result["status"] == "timeout" and "0.2s" in result["stderr"]


@pytest.mark.asyncio
async def test_a_shell_that_exits_is_an_error_not_a_timeout(run):
    result, manager, elapsed = await run(FakeShell(), "exit", timeout=30.0)

    assert result["status"] == "error" and "shell ended" in result["stderr"]
    assert elapsed < 2.0 and manager.created == []


@pytest.mark.asyncio
async def test_a_stale_shell_is_recreated_before_the_command_not_after(run):
    stale = FakeShell()
    stale.alive = False

    result, manager, _ = await run(stale, "true")

    assert manager.created == ["pty-1"]
    assert result["status"] == "success" and stale.writes == []


@pytest.mark.asyncio
async def test_a_multi_line_command_echo_is_not_its_output(run):
    """bash echoes each continuation line behind PS2 ('> '); none of that is output (#17074 review)."""
    loop = "for i in 1 2; do\necho $i\ndone"

    result, _, _ = await run(FakeShell(results={loop: ("1\r\n2", 0)}), loop)

    assert result["stdout"] == "1\n2"


@pytest.mark.asyncio
async def test_output_the_transcript_cap_already_dropped_is_marked_not_passed_off_as_whole(run):
    shell = FakeShell(results={"make": ("building everything\r\nall done", 0)}, drops_output=True)

    result, _, _ = await run(shell, "make")

    assert result["stdout"].startswith(TRUNCATED_NOTE)
    assert result["stdout"].endswith("all done") and result["return_code"] == 0


@pytest.mark.asyncio
async def test_a_command_finishing_at_the_deadline_reports_its_exit_code_not_a_timeout(run):
    """Output already on the wire at the deadline gets one more read before the cancel (#17074 review)."""
    shell = FakeShell(results={"slow": ("done", 3)}, finishes_after=("slow", 0.32))

    result, manager, _ = await run(shell, "slow", timeout=0.3)

    assert (result["status"], result["return_code"], result["stdout"]) == ("error", 3, "done")
    assert manager.closed == [], "a finished command is not cancelled"


# --- One command at a time per session, whichever path started it (#20249) ---


HELD = 3600.0  # a command that returns only when the test releases it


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


async def _settle():
    """Yield to the event loop so anything runnable has run; ordering, not wall-clock time."""
    for _ in range(50):
        await asyncio.sleep(0)


def _release(shell, command):
    """Let a held ``finishes_after`` command return now; the test, not the clock, decides when."""
    shell.pending = (time.monotonic(), command)


@pytest.mark.asyncio
async def test_two_commands_in_one_session_never_overlap(monkeypatch):
    """#20249: a second command waits for the first; the lock is held for the execution only."""
    shell = FakeShell(finishes_after=("sleep 5", HELD), results={"sleep 5": ("a", 0), "echo b": ("b", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()

    first = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 5"))
    await _until(lambda: _typed(shell, "sleep 5"))
    second = asyncio.ensure_future(executor.execute_in_pty(session, "echo b"))
    await _settle()
    assert not _typed(shell, "echo b"), "the second command must wait for the first to finish"
    assert executor._exec_lock(session.session_id).locked()

    _release(shell, "sleep 5")
    assert (await bounded(first))["status"] == "success"
    assert (await bounded(second))["status"] == "success"
    assert not executor._exec_lock(session.session_id).locked()


@pytest.mark.asyncio
async def test_the_handle_names_the_running_command_and_cancel_stops_it_not_the_waiter(monkeypatch):
    """#20249 review: a queued command must not take the handle.

    Cancel hits the holder (SIGINT), then the waiter runs.
    """
    shell = FakeShell(hangs={"sleep 999"}, finishes_after=("echo next", HELD), results={"echo next": ("n", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()

    holder = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 999", timeout=30.0))
    await _until(lambda: _typed(shell, "sleep 999"))
    handle = session.running_command_task
    waiter = asyncio.ensure_future(executor.execute_in_pty(session, "echo next"))
    await _settle()
    assert session.running_command_task is handle and session.has_running_task()

    assert await session.cancel_running_task() is True
    assert "\x03" in shell.writes, "the RUNNING command receives the cancel"
    shell.busy = False  # Ctrl+C ended it, as in a real shell
    await _until(lambda: _typed(shell, "echo next"))
    # the waiter's command is held, so it is still the running one here; the test decides when it ends
    assert session.has_running_task() and session.running_command_task is not handle
    _release(shell, "echo next")
    assert (await bounded(waiter))["status"] == "success"
    assert not session.has_running_task()
    holder.cancel()


@pytest.mark.asyncio
async def test_a_command_that_cannot_get_the_lock_in_time_reports_session_busy(monkeypatch):
    """#20249: the wait is bounded by AGENT_COMMAND_TIMEOUT_S; the waiter gets the normal error result."""
    shell = FakeShell(hangs={"sleep 999"})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    monkeypatch.setattr(executor_module, "AGENT_COMMAND_TIMEOUT_S", 0.05)
    executor, session = CommandExecutor(), _session()

    holder = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 999", timeout=30.0))
    await _until(lambda: _typed(shell, "sleep 999"))
    result = await bounded(executor.execute_in_pty(session, "echo late"))

    assert result["status"] == "error" and "session busy" in result["stderr"]
    assert not _typed(shell, "echo late")
    assert executor._exec_lock(session.session_id).locked(), "the holder still holds it"
    holder.cancel()
    with pytest.raises(asyncio.CancelledError):
        await bounded(holder)
    assert not executor._exec_lock(session.session_id).locked()


@pytest.mark.asyncio
async def test_different_sessions_do_not_block_each_other(monkeypatch):
    slow_shell, fast_shell = FakeShell(hangs={"sleep 999"}), FakeShell(results={"echo x": ("x", 0)})
    shells = {"pty-slow": slow_shell, "pty-fast": fast_shell}

    class _Manager:
        def get_session(self, pty_id):
            return shells[pty_id]

    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", _Manager())
    executor = CommandExecutor()

    hung = asyncio.ensure_future(executor.execute_in_pty(_session("s-slow", "pty-slow"), "sleep 999", timeout=30.0))
    await _until(lambda: _typed(slow_shell, "sleep 999"))
    result = await bounded(executor.execute_in_pty(_session("s-fast", "pty-fast"), "echo x"))

    assert result["status"] == "success"
    hung.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hung


def _service_for(executor, session):
    service = AgentTerminalService.__new__(AgentTerminalService)
    service.command_executor = executor

    class _Approval:
        async def cleanup_approval_lock(self, _sid):
            return None

    class _Sessions:
        async def get_session(self, _sid):
            return session

        async def close_session(self, _sid):
            return True

    service.approval_handler, service.session_manager = _Approval(), _Sessions()
    return service


@pytest.mark.asyncio
async def test_closing_a_session_stops_its_command_then_forgets_the_lock(monkeypatch):
    """#20249: close_session cancels the running command first; a held lock is never popped from under it."""
    shell = FakeShell(hangs={"sleep 999"})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()
    service = _service_for(executor, session)
    running = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 999", timeout=30.0))
    await _until(lambda: _typed(shell, "sleep 999"))

    assert await service.close_session("s-1") is True
    with pytest.raises(asyncio.CancelledError):
        await running

    assert "\x03" in shell.writes
    assert "s-1" not in executor._exec_locks and "s-1" not in executor._closing


def test_closing_an_idle_session_forgets_its_lock():
    executor = CommandExecutor()
    lock = executor._exec_lock("s-1")
    assert executor._exec_lock("s-1") is lock

    executor.release_exec_lock("s-1")
    executor.release_exec_lock("s-1")  # closing twice is harmless

    assert "s-1" not in executor._exec_locks


@pytest.mark.asyncio
async def test_a_command_waiting_when_its_session_closes_does_not_run(monkeypatch):
    """#20249: the queued waiter gets the lock after close; it returns "session closed" and writes nothing."""
    shell = FakeShell(hangs={"sleep 999"}, results={"echo late": ("l", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()
    service = _service_for(executor, session)
    holder = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 999", timeout=30.0))
    await _until(lambda: _typed(shell, "sleep 999"))
    waiter = asyncio.ensure_future(executor.execute_in_pty(session, "echo late"))
    await _settle()

    assert await service.close_session("s-1") is True
    with pytest.raises(asyncio.CancelledError):
        await bounded(holder)
    result = await bounded(waiter)

    assert result["status"] == "error" and "session closed" in result["stderr"]
    assert not _typed(shell, "echo late")
    assert "s-1" not in executor._exec_locks and not executor._exec_lock("s-1").locked()


@pytest.mark.asyncio
async def test_a_held_for_approval_command_takes_no_lock(monkeypatch):
    """#20249: a pending approval holds nothing; the approved command waits only for the one running."""
    shell = FakeShell(finishes_after=("sleep 5", HELD), results={"sleep 5": ("a", 0), "echo held": ("h", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    executor, session = CommandExecutor(), _session()
    session.pending_approval = {"command_id": "c-1", "command": "echo held"}  # waiting; nothing is executing
    assert not executor._exec_lock(session.session_id).locked()

    run_line = asyncio.ensure_future(executor.execute_in_pty(session, "sleep 5"))
    await _until(lambda: _typed(shell, "sleep 5"))
    assert executor._exec_lock(session.session_id).locked()  # the run-line command holds it; the approval does not
    approved = asyncio.ensure_future(executor.execute_in_pty(session, "echo held"))
    await _settle()
    assert not _typed(shell, "echo held"), "the approved command must wait for the running one"
    assert executor._exec_lock(session.session_id).locked()

    _release(shell, "sleep 5")
    assert (await run_line)["status"] == "success"
    assert (await approved)["status"] == "success"
    assert not executor._exec_lock(session.session_id).locked()


@pytest.mark.asyncio
async def test_an_interactive_command_runs_with_stdin_detached_so_the_marker_is_never_its_input(run):
    """#17076: a stdin reader would take the typed-ahead marker line as input; it gets /dev/null."""
    detached = "{ sudo apt update\n} </dev/null"
    shell = FakeShell(results={detached: ("done", 0)})

    result, _, _ = await run(shell, "sudo apt update")

    typed = shell.writes[0]
    assert typed.startswith(detached + "\n"), typed
    assert result == {"status": "success", "stdout": "done", "stderr": "", "return_code": 0, "stdin_detached": True}


@pytest.mark.asyncio
async def test_a_command_that_reads_no_stdin_is_typed_as_is(run):
    shell = FakeShell(results={"ls": ("a", 0)})

    result, _, _ = await run(shell, "ls")

    assert shell.writes[0].startswith("ls\n")
    assert "stdin_detached" not in result


@pytest.mark.asyncio
async def test_a_multi_line_stdin_detached_command_is_sliced_by_its_wrapped_echo(run, monkeypatch):
    """#17076: the wrapper adds a line; slicing by the unwrapped count would leak '> } </dev/null' into stdout."""
    command = "sudo tee /tmp/x <<EOF\nline\nEOF"
    detached = "{ " + command + "\n} </dev/null"
    shell = FakeShell(results={detached: ("first\r\nsecond", 0)})
    echo_lengths = []
    real = executor_module.output_since

    def spy(pty, start, typed, marker):
        echo_lengths.append(typed.count("\n") + 1)
        return real(pty, start, typed, marker)

    monkeypatch.setattr(executor_module, "output_since", spy)

    result, _, _ = await run(shell, command)

    assert shell.writes[0].startswith(detached + "\n"), shell.writes[0]
    assert echo_lengths == [command.count("\n") + 2] == [4]
    assert result["stdout"] == "first\nsecond"
    assert result["stdin_detached"] is True


@pytest.mark.asyncio
async def test_a_refused_command_returns_an_error_promptly_and_types_nothing(monkeypatch):
    """A session with no workspace is refused fail-closed, and the caller gets that answer, never a wait (#22605)."""
    shell = FakeShell(results={"ls": ("a.txt", 0)})
    monkeypatch.setattr(simple_pty_module, "simple_pty_manager", FakeManager(shell))
    refusal = WorkspaceUnavailable("the session has no authenticated user and organization, so no workspace")
    monkeypatch.setattr(executor_module, "session_workspace_dir", AsyncMock(side_effect=refusal))
    session = AgentTerminalSession(
        session_id="s-1", agent_id="agent-1", agent_role=AgentRole.CHAT_AGENT, pty_session_id="pty-1"
    )

    result = await bounded(CommandExecutor().execute_in_pty(session, "ls", timeout=30.0))

    assert result["status"] == "error" and "no workspace" in result["stderr"]
    assert not shell.writes, "a refused command must not reach the shell"
