# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fence kills the shell's whole process group, and only the shell instance its holder started (#23221)."""

import asyncio
import gc
import logging
import os
import signal
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.ssot_constants import TimingConstants
from services import pty_process_group, simple_pty
from services.agent_terminal import session_workspace, workspace_fence
from services.agent_terminal.workspace_fence import stop_holder_commands
from testkit import workspace_registries
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats
from testkit.fake_proc import fake_proc


def _running_shell(monkeypatch, order):
    """A ``SimplePTY`` over a mocked, still-running bash that records the order of the group kill and the leader's."""
    popen = MagicMock()
    popen.return_value.pid = 4242
    popen.return_value.poll.return_value = None
    popen.return_value.terminate.side_effect = lambda: order.append("terminate")
    popen.return_value.wait.side_effect = lambda timeout=None: order.append("wait")
    popen.return_value.kill.side_effect = lambda: order.append("kill")
    fake_proc(monkeypatch, {4242: (4242, 4242, 1000)})
    monkeypatch.setattr(simple_pty.subprocess, "Popen", popen)
    monkeypatch.setattr(simple_pty.os, "close", MagicMock())
    monkeypatch.setattr(simple_pty.os, "getpgrp", lambda: 1)
    monkeypatch.setattr(simple_pty.os, "killpg", lambda pgid, sig: order.append(("killpg", pgid, sig)))
    shell = simple_pty.SimplePTY("s")
    shell._spawn_bash_process(5, {}, "/ws")
    return shell


def test_cleanup_terminates_the_leader_and_waits_before_it_kills_the_stragglers_of_the_group(monkeypatch):
    order = []
    shell = _running_shell(monkeypatch, order)

    shell.cleanup()

    assert order == ["terminate", "wait", ("killpg", 4242, signal.SIGKILL)]


def test_cleanup_kills_the_group_even_when_the_leader_had_to_be_killed_too(monkeypatch):
    order = []
    shell = _running_shell(monkeypatch, order)
    waits = iter([TimeoutError, None])

    def _wait(timeout=None):
        order.append("wait")
        if next(waits):
            raise TimeoutError

    shell.process.wait.side_effect = _wait

    shell.cleanup()

    assert order == ["terminate", "wait", "kill", "wait", ("killpg", 4242, signal.SIGKILL)]


def test_a_group_that_already_ended_is_a_debug_line_not_an_error(monkeypatch):
    shell = _running_shell(monkeypatch, [])
    logged = MagicMock()
    monkeypatch.setattr(pty_process_group, "logger", logged)

    def _gone(pgid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(simple_pty.os, "killpg", _gone)

    shell.cleanup()

    logged.error.assert_not_called()
    logged.debug.assert_called_once()


def test_cleanup_kills_the_recorded_group_after_the_leader_has_already_exited(monkeypatch):
    """A background writer outlives its shell: the group recorded at spawn is signalled, not looked up from the pid."""
    order = []
    shell = _running_shell(monkeypatch, order)
    shell.process.poll.return_value = 0
    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})

    shell.cleanup()

    assert order == ["terminate", "wait", ("killpg", 4242, signal.SIGKILL)]


def test_a_cleaned_up_shell_signals_no_group_again(monkeypatch):
    order = []
    shell = _running_shell(monkeypatch, order)
    shell.cleanup()
    order.clear()

    assert shell.send_signal(signal.SIGKILL) is False
    shell.cleanup()

    assert not [step for step in order if isinstance(step, tuple)]


@pytest.mark.asyncio
async def test_a_shell_no_longer_listed_but_still_running_is_killed_by_its_own_handle():
    bound = MagicMock()
    bound.is_alive.return_value = True
    manager = MagicMock()
    manager.get_session.return_value = None
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    assert stop_holder_commands("h") == 1

    bound.send_signal.assert_called_once_with(signal.SIGKILL, whole_session=True)
    manager.close_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_dead_unlisted_shell_still_has_its_group_signalled_quietly_and_is_cleaned_up(monkeypatch):
    bound = MagicMock()
    bound.is_alive.return_value = False
    bound.send_signal.return_value = False  # the group had ended too
    manager = MagicMock()
    manager.get_session.return_value = None
    logged = MagicMock()
    monkeypatch.setattr(workspace_fence, "logger", logged)
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    stop_holder_commands("h")

    bound.send_signal.assert_called_once_with(signal.SIGKILL, whole_session=True)
    bound.cleanup.assert_called_once_with()
    assert not [c for c in logged.warning.call_args_list if c.args[0].startswith("Could not signal")]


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


@pytest.mark.asyncio
async def test_an_unlisted_running_shell_is_signalled_then_cleaned_up_to_release_its_fd_and_threads():
    bound = MagicMock()
    bound.is_alive.return_value = True
    manager = MagicMock()
    manager.get_session.return_value = None
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    stop_holder_commands("h")

    bound.send_signal.assert_called_once_with(signal.SIGKILL, whole_session=True)
    bound.cleanup.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_failed_signal_to_an_unlisted_shell_warns_and_it_is_still_cleaned_up(monkeypatch):
    bound = MagicMock()
    bound.is_alive.return_value = True
    bound.send_signal.return_value = False
    manager = MagicMock()
    manager.get_session.return_value = None
    logged = MagicMock()
    monkeypatch.setattr(workspace_fence, "logger", logged)
    workspace_fence.bind_shell("h", "conv-1", manager, bound)

    stop_holder_commands("h")

    assert [c.args[1:] for c in logged.warning.call_args_list if c.args[0].startswith("Could not signal")] == [
        ("conv-1",)
    ]
    bound.cleanup.assert_called_once_with()


@pytest.mark.parametrize("own", ["getpgrp", "getsid", "getpid"])
def test_the_backends_own_group_session_and_pid_are_never_signalled(monkeypatch, own):
    logged, killpg = MagicMock(), MagicMock()
    monkeypatch.setattr(pty_process_group, "logger", logged)
    monkeypatch.setattr(pty_process_group.os, own, lambda *args: 77)
    monkeypatch.setattr(pty_process_group.os, "killpg", killpg)

    assert pty_process_group.ShellGroup(77, 1, "s").send(signal.SIGKILL, whole_session=True) is False
    killpg.assert_not_called()
    logged.error.assert_called_once()


def _spawn(script: str, shell_name: str = "sh"):
    """A real leader of its own session running *script*, and the pid of the background job it printed."""
    leader = subprocess.Popen(  # noqa: S603 -- a fixed argv, no input
        [shell_name, "-c", script], stdout=subprocess.PIPE, text=True, start_new_session=True
    )
    shell = simple_pty.SimplePTY("s")
    shell.process, shell._group = leader, pty_process_group.ShellGroup.of_leader(leader.pid, "s")
    return shell, leader, int(leader.stdout.readline())


def _alive(pid: int) -> bool:
    """Whether *pid* still runs (a zombie awaiting its parent's wait has ended)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.asyncio
async def test_a_beat_left_by_a_test_is_awaited_and_forgotten_not_destroyed_pending(leasing, caplog):
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    beat = next(iter(session_workspace._heartbeats.values()))
    assert not beat.done()

    await workspace_registries.stop_beats()
    workspace_registries.clear_registries()

    assert beat.cancelled() or beat.done()
    del beat
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        gc.collect()
        await asyncio.sleep(0)
    assert not session_workspace._heartbeats
    assert "Task was destroyed" not in caplog.text


@pytest.mark.asyncio
async def test_a_beat_left_with_no_stop_fails_the_guard_that_names_the_conftest_import(leasing):
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    with pytest.raises(pytest.fail.Exception, match="stop_workspace_beats") as failed:
        workspace_registries.fail_on_left_beats(workspace_registries._relative(Path(__file__).parent))
    assert "autobot-backend/services/agent_terminal/conftest.py" in str(failed.value)

    await workspace_registries.stop_beats()
    workspace_registries.fail_on_left_beats()  # stopped: nothing is left running


async def _killed_by(shell, leader, child, stop):
    try:
        assert _alive(child)
        stop()
        await eventually(lambda: not _alive(child), deadline=TimingConstants.MICRO_DELAY * 100)  # 10s
    finally:
        leader.stdout.close()
        if leader.poll() is None:
            leader.kill()
            leader.wait()
        if _alive(child):
            os.kill(child, signal.SIGKILL)


@pytest.mark.asyncio
async def test_a_job_of_set_m_in_a_group_of_its_own_is_killed_with_the_shell():
    """With job control a background job leads its own group: the shell's group alone would miss it."""
    shell, leader, child = _spawn("set -m; sleep 30 & echo $!; wait", "bash")
    assert os.getpgid(child) != leader.pid and os.getsid(child) == leader.pid

    await _killed_by(shell, leader, child, lambda: shell.send_signal(signal.SIGKILL, whole_session=True))


@pytest.mark.asyncio
async def test_a_writer_left_by_an_exited_shell_is_killed_through_the_recorded_group():
    shell, leader, child = _spawn("sleep 30 & echo $!", "sh")
    leader.wait()  # the shell is gone and reaped; its background job is not

    await _killed_by(shell, leader, child, lambda: shell.send_signal(signal.SIGKILL, whole_session=True))


@pytest.mark.asyncio
async def test_cleanup_kills_a_child_of_its_own_group_that_the_leader_left_running():
    """A real leader that started a background ``sleep``: ``terminate`` kills only the leader."""
    shell, leader, child = _spawn("sleep 30 & echo $!; wait", "sh")

    await _killed_by(shell, leader, child, shell.cleanup)
