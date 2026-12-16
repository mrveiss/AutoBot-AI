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

from services import simple_pty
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


def _shell(monkeypatch, procs):
    popen = MagicMock()
    popen.return_value.pid = 4242
    popen.return_value.poll.return_value = None
    fake_proc(monkeypatch, dict(procs))
    monkeypatch.setattr(simple_pty.subprocess, "Popen", popen)
    monkeypatch.setattr(simple_pty.os, "close", MagicMock())
    shell = simple_pty.SimplePTY("s")
    shell._spawn_bash_process(5, {}, "/ws")
    return shell, popen


@pytest.mark.parametrize(
    "table",
    [
        pytest.param({}, id="nothing-is-left-of-the-group"),
        pytest.param({4242: (4242, 4242, 2000)}, id="the-number-went-to-a-newer-process"),
        pytest.param({4300: (4242, 4242, 500)}, id="a-member-older-than-the-shell"),
    ],
)
def test_a_recorded_group_with_no_verified_member_is_never_signalled(monkeypatch, sent, table):
    shell, _ = _shell(monkeypatch, LEADER)
    fake_proc(monkeypatch, table)

    assert shell.send_signal(signal.SIGKILL, whole_session=True) is False
    shell.cleanup()

    assert sent == []


def test_a_member_started_after_the_shell_is_signalled_even_when_the_leader_is_gone(monkeypatch, sent):
    shell, _ = _shell(monkeypatch, LEADER)
    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})

    assert shell.send_signal(signal.SIGKILL) is True

    assert sent == [("killpg", 4242, signal.SIGKILL)]


def test_a_user_signal_reaches_the_group_but_not_the_other_groups_of_the_session(monkeypatch, sent):
    shell, _ = _shell(monkeypatch, {**LEADER, 4301: (4301, 4242, 1100)})  # a job of ``set -m``

    assert shell.send_signal(signal.SIGINT) is True

    assert sent == [("killpg", 4242, signal.SIGINT)]


def test_a_fence_signals_the_group_and_the_jobs_of_other_groups_in_one_pass(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, {**LEADER, 4301: (4301, 4242, 1100)})

    assert shell.send_signal(signal.SIGKILL, whole_session=True) is True
    shell.cleanup()  # the close that follows a fence does not sweep again

    assert sent == [("killpg", 4242, signal.SIGKILL), ("kill", 4301, signal.SIGKILL)]


def test_a_shell_whose_leader_exited_with_a_verified_member_is_still_signalled_by_the_fence(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    popen.return_value.poll.return_value = 0
    fake_proc(monkeypatch, {4300: (4242, 4242, 1100)})

    assert shell.is_alive() is False and shell._group is not None
    workspace_fence._signal_group(shell, "conv-1")

    assert sent == [("killpg", 4242, signal.SIGKILL)]


def test_a_shell_that_exited_with_nothing_of_its_group_left_forgets_the_group(monkeypatch, sent):
    shell, popen = _shell(monkeypatch, LEADER)
    popen.return_value.poll.return_value = 0
    fake_proc(monkeypatch, {})

    assert shell.is_alive() is False

    assert shell._group is None and shell.send_signal(signal.SIGKILL, whole_session=True) is False
    assert sent == []
