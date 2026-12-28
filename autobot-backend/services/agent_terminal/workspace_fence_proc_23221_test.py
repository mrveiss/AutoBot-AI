# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A recorded process group is signalled only while verifiably the shell's, and only a fence sweeps the session (#23221).

The process table is faked (``testkit.fake_proc``): ``pid -> (group, session, start time)``. The shell leads group and
session 4242 and started at tick 1000.
"""

import signal
from unittest.mock import MagicMock

import pytest

from services import pty_process_group, simple_pty
from services.agent_terminal import workspace_fence
from testkit.fake_proc import fake_proc

LEADER = {4242: (4242, 4242, 1000)}


@pytest.fixture
def sent(monkeypatch):
    """The signals that went out: ``("killpg", pgid, sig)`` and ``("kill", pid, sig)``."""
    calls = []
    monkeypatch.setattr(simple_pty.os, "getpgrp", lambda: 1)
    monkeypatch.setattr(simple_pty.os, "killpg", lambda pgid, sig: calls.append(("killpg", pgid, sig)))
    monkeypatch.setattr(simple_pty.os, "kill", lambda pid, sig: calls.append(("kill", pid, sig)))
    return calls


def _shell(monkeypatch, procs, own_group=None):
    popen = MagicMock()
    popen.return_value.pid = 4242
    popen.return_value.poll.return_value = None
    fake_proc(monkeypatch, dict(procs), own_group)
    monkeypatch.setattr(simple_pty.subprocess, "Popen", popen)
    monkeypatch.setattr(simple_pty.os, "close", MagicMock())
    shell = simple_pty.SimplePTY("s")
    shell._spawn_bash_process(5, {}, "/ws")
    return shell, popen


def _leader_gone(popen):
    popen.return_value.poll.return_value = 0


@pytest.mark.parametrize(
    "table",
    [
        pytest.param({}, id="nothing-is-left-of-the-group"),
        pytest.param({4242: (4242, 4242, 2000)}, id="the-number-went-to-a-newer-process"),
        pytest.param({4300: (4242, 4242, 500)}, id="a-member-older-than-the-shell"),
        pytest.param(
            {4242: (900, 900, 2000), 4300: (4242, 4242, 1100)}, id="the-number-went-elsewhere-so-the-group-is-empty"
        ),
    ],
)
def test_a_recorded_group_with_no_verified_member_is_never_signalled(monkeypatch, sent, table):
    shell, popen = _shell(monkeypatch, LEADER)
    _leader_gone(popen)
    fake_proc(monkeypatch, table)

    assert shell.send_signal(signal.SIGKILL, whole_session=True) is False
    shell.cleanup()

    assert sent == []


def test_a_member_started_after_the_shell_is_signalled_even_when_the_leader_is_gone(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    _leader_gone(popen)
    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})

    assert shell.send_signal(signal.SIGKILL) is True

    assert sent == [("killpg", 4242, signal.SIGKILL)]


def test_a_user_signal_reaches_the_group_but_not_the_other_groups_of_the_session(monkeypatch, sent):
    shell, _ = _shell(monkeypatch, {**LEADER, 4301: (4301, 4242, 1100)})  # a job of ``set -m``

    assert shell.send_signal(signal.SIGINT) is True

    assert sent == [("killpg", 4242, signal.SIGINT)]


def test_a_signal_to_a_live_shell_needs_no_proc_at_all(monkeypatch, sent):
    shell, _ = _shell(monkeypatch, LEADER)

    def _unreadable():
        raise AssertionError("the group of an unreaped leader is signalled without a /proc look-up")

    monkeypatch.setattr(pty_process_group, "_list_pids", _unreadable)

    assert shell.send_signal(signal.SIGINT) is True

    assert sent == [("killpg", 4242, signal.SIGINT)]


def test_a_fence_signals_the_group_and_the_jobs_of_other_groups_and_the_close_sweeps_once_more(monkeypatch, sent):
    """What forked between the fence's scan and its kill is found by the scan of the close that follows."""
    shell, _ = _shell(monkeypatch, {**LEADER, 4301: (4301, 4242, 1100)})

    assert shell.send_signal(signal.SIGKILL, whole_session=True) is True
    assert sent == [("killpg", 4242, signal.SIGKILL), ("kill", 4301, signal.SIGKILL)]
    fake_proc(monkeypatch, {**LEADER, 4301: (4301, 4242, 1100), 4400: (4301, 4242, 1200)})  # the job forked
    shell.cleanup()

    assert ("kill", 4400, signal.SIGKILL) in sent


def test_a_fence_that_found_nothing_leaves_the_close_nothing_to_sweep(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    _leader_gone(popen)
    fake_proc(monkeypatch, {})
    assert shell.send_signal(signal.SIGKILL, whole_session=True) is False

    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})
    shell.cleanup()

    assert sent == []


def test_a_shell_whose_leader_exited_with_a_verified_member_is_still_signalled_by_the_fence(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    _leader_gone(popen)
    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})

    assert shell.is_alive() is False and shell._group is not None
    workspace_fence._signal_group(shell, "conv-1")

    assert sent == [("killpg", 4242, signal.SIGKILL)]


def test_is_alive_never_scans_proc(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    _leader_gone(popen)

    def _unreadable():
        raise AssertionError("is_alive is asked often: it does not look at /proc")

    monkeypatch.setattr(pty_process_group, "_list_pids", _unreadable)

    assert shell.is_alive() is False


def test_in_a_foreign_pid_namespace_a_gone_leaders_group_fails_closed_but_a_live_one_is_signalled(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER, own_group=999)  # the backend's group number is not the one it reads
    assert shell._group.since is None
    assert shell.send_signal(signal.SIGINT) is True
    sent.clear()
    _leader_gone(popen)

    assert shell.send_signal(signal.SIGKILL, whole_session=True) is False

    assert sent == []


def test_a_close_with_no_verifiable_group_kills_it_while_the_leader_is_alive(monkeypatch, sent):
    """With ``/proc`` unreadable nothing can be verified once the leader is gone, so the close signals first."""
    shell, popen = _shell(monkeypatch, LEADER, own_group=999)

    shell.cleanup()

    assert sent == [("killpg", 4242, signal.SIGKILL)]
    popen.return_value.terminate.assert_called_once()


def test_an_error_while_stopping_the_leader_does_not_skip_the_sweep(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    popen.return_value.wait.side_effect = RuntimeError("wait failed")
    popen.return_value.kill.side_effect = RuntimeError("kill failed")

    shell.cleanup()

    assert ("killpg", 4242, signal.SIGKILL) in sent and shell.process is None
