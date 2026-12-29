# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""kill_and_reap stops a timed-out child and reaps it (#18056)."""

import asyncio
import os
import signal
import sys
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from autobot_shared import subprocess_reap
from autobot_shared.process_group import process_group_is_dead
from autobot_shared.subprocess_reap import (
    communicate_or_kill,
    communicate_within,
    kill_and_reap,
    sudo_argv_within,
    wait_or_kill,
)


@pytest.mark.parametrize("seconds", [7, 30, 60.9, 600.0])
def test_a_sudo_command_is_ended_by_root_before_its_caller_gives_up(seconds):
    """#23744: SIGTERM, and SIGKILL after it, both come before *seconds* have passed."""
    sudo, tool, kill_after, limit, *command = sudo_argv_within(seconds, "chown", "-R", "x")
    assert (sudo, tool, command) == ("sudo", "timeout", ["chown", "-R", "x"])
    assert 0 < int(limit) and int(limit) + int(kill_after.partition("=")[2]) < seconds


@pytest.mark.asyncio
@pytest.mark.parametrize(("returncode", "timed_out"), [(124, True), (137, True), (-9, True), (1, False), (0, False)])
async def test_the_end_that_root_made_is_a_timeout_for_the_caller_too(returncode, timed_out):
    child = MagicMock(returncode=returncode, communicate=AsyncMock(return_value=(b"out", b"")))
    if timed_out:
        with pytest.raises(asyncio.TimeoutError):
            await communicate_within(child, timeout=5)
    else:
        assert await communicate_within(child, timeout=5) == (b"out", b"")


@pytest.mark.parametrize("seconds", [0.5, 6.9])
def test_a_limit_that_leaves_root_no_time_is_refused(seconds):
    """The caller would give up first and leave the command running. To ``timeout`` a 0 even means no limit."""
    with pytest.raises(ValueError, match="too short"):
        sudo_argv_within(seconds, "true")


@pytest.mark.asyncio
async def test_a_timed_out_child_is_killed_and_reaped():
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(process.communicate(), timeout=0.2)
    assert process.returncode is None  # the wait was cancelled, the child was not
    await kill_and_reap(process)
    assert process.returncode is not None


@pytest.mark.asyncio
async def test_an_exited_child_is_a_no_op():
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    await process.wait()
    await kill_and_reap(process)
    assert process.returncode == 0


@pytest.mark.asyncio
async def test_process_group_kills_the_grandchild_too():
    code = "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']); print(p.pid,flush=True); time.sleep(60)"
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, stdout=asyncio.subprocess.PIPE, start_new_session=True
    )
    grandchild = int((await process.stdout.readline()).decode())
    await kill_and_reap(process, process_group=True)
    assert process.returncode is not None
    for _ in range(50):
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.1)
    pytest.fail("the grandchild survived the group kill")


_IGNORES_SIGTERM = (
    "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up',flush=True); time.sleep(60)"
)


@pytest.mark.asyncio
async def test_terminate_first_lets_a_cooperative_child_exit_on_sigterm():
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
    await kill_and_reap(process, terminate_first=True)
    assert process.returncode == -signal.SIGTERM  # SIGTERM was enough; no SIGKILL followed


@pytest.mark.asyncio
async def test_terminate_first_escalates_to_sigkill_after_the_grace():
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _IGNORES_SIGTERM, stdout=asyncio.subprocess.PIPE
    )
    await process.stdout.readline()  # the handler is installed
    await kill_and_reap(process, terminate_first=True, grace=0.3, bounded=False)  # a slow host still reaps it
    assert process.returncode == -signal.SIGKILL


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [{}, {"bounded": True}], ids=["by-default", "explicit"])
async def test_bounded_wait_returns_when_the_child_is_not_reaped_in_time(monkeypatch, asked):
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")

    async def _never_exits():
        await asyncio.sleep(60)

    real_wait = process.wait
    monkeypatch.setattr(process, "wait", _never_exits)
    logger = MagicMock()
    monkeypatch.setattr(subprocess_reap, "logger", logger)
    await asyncio.wait_for(kill_and_reap(process, grace=0.2, **asked), timeout=5)  # returns, does not hang
    logger.warning.assert_called_once()  # the kill-but-not-reaped state is said once, by the helper
    monkeypatch.setattr(process, "wait", real_wait)
    await process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "returncode_after_kill, said", [(None, "was not reaped"), (-signal.SIGKILL, "pipes were still open")]
)
async def test_the_warning_tells_a_stuck_child_from_a_held_pipe(monkeypatch, returncode_after_kill, said):
    process = MagicMock(pid=4242, returncode=None)
    process.kill.side_effect = lambda: setattr(process, "returncode", returncode_after_kill)

    async def _never_returns():
        await asyncio.sleep(60)

    process.wait = _never_returns
    logger = MagicMock()
    monkeypatch.setattr(subprocess_reap, "logger", logger)
    await asyncio.wait_for(kill_and_reap(process, grace=0.05), timeout=5)
    logger.warning.assert_called_once()
    assert said in logger.warning.call_args.args[0]


def _spy_signals(monkeypatch) -> list[int]:
    """Record every real signal os.killpg sends (the signal-0 liveness probes are left out)."""
    sent: list[int] = []
    real = os.killpg

    def _killpg(pgid, sig):
        if sig:
            sent.append(sig)
        return real(pgid, sig)

    monkeypatch.setattr(os, "killpg", _killpg)
    return sent


_SPAWNS_SIGTERM_IGNORER = (
    "import subprocess,sys,time; p=subprocess.Popen([sys.executable,'-c'," + repr(_IGNORES_SIGTERM) + "]);"
    "time.sleep(60)"
)


@pytest.mark.asyncio
async def test_group_terminate_first_sigkills_a_sibling_that_ignores_sigterm(monkeypatch):
    sent = _spy_signals(monkeypatch)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _SPAWNS_SIGTERM_IGNORER, start_new_session=True, stdout=asyncio.subprocess.PIPE
    )
    # the sibling prints "up" once its handler is installed; the fixture inherits stdout, so read it from the pipe
    assert await asyncio.wait_for(process.stdout.readline(), timeout=10) == b"up\n"
    await kill_and_reap(process, process_group=True, terminate_first=True, bounded=True, grace=0.5)
    assert process.returncode == -signal.SIGTERM  # the leader died on SIGTERM, the sibling did not
    assert sent == [signal.SIGTERM, signal.SIGKILL]
    assert process_group_is_dead(process.pid)


@pytest.mark.asyncio
async def test_group_terminate_first_sends_no_sigkill_when_the_group_dies_on_sigterm(monkeypatch):
    sent = _spy_signals(monkeypatch)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", start_new_session=True
    )
    await kill_and_reap(process, process_group=True, terminate_first=True, grace=2.0)
    assert sent == [signal.SIGTERM]
    assert process_group_is_dead(process.pid)


@pytest.mark.asyncio
async def test_group_kill_of_an_already_gone_group_is_a_no_op(monkeypatch):
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass", start_new_session=True)
    await process.wait()
    sent = _spy_signals(monkeypatch)  # killpg raises ProcessLookupError: the group is gone
    await kill_and_reap(process, process_group=True, terminate_first=True, grace=0.2)
    assert process_group_is_dead(process.pid)
    assert sent == [signal.SIGTERM]  # ProcessLookupError was swallowed and nothing escalated to SIGKILL


@pytest.mark.asyncio
async def test_group_that_survives_sigkill_is_logged_as_an_error(monkeypatch):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)", start_new_session=True
    )
    logger = MagicMock()
    monkeypatch.setattr(subprocess_reap, "logger", logger)

    async def _never_dead(pgid, timeout_s):
        return False

    monkeypatch.setattr(subprocess_reap, "wait_for_process_group_death", _never_dead)
    await kill_and_reap(process, process_group=True, terminate_first=True, grace=0.2)
    logger.error.assert_called_once()


@pytest.mark.asyncio
async def test_group_sigkill_arrives_within_one_grace_when_leader_and_sibling_ignore_sigterm(monkeypatch):
    """One deadline covers the leader wait and the group probe: SIGKILL follows after ~grace, not 2 x grace."""
    sent_at: dict[int, float] = {}
    real = os.killpg

    def _killpg(pgid, sig):
        if sig:
            sent_at.setdefault(sig, time.monotonic())
        return real(pgid, sig)

    monkeypatch.setattr(os, "killpg", _killpg)
    code = (
        "import signal,subprocess,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "p=subprocess.Popen([sys.executable,'-c'," + repr(_IGNORES_SIGTERM) + "],stdout=sys.stdout); time.sleep(60)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", code, start_new_session=True, stdout=asyncio.subprocess.PIPE
    )
    assert await asyncio.wait_for(process.stdout.readline(), timeout=10) == b"up\n"
    await kill_and_reap(process, process_group=True, terminate_first=True, bounded=True, grace=1.0)
    assert sent_at[signal.SIGKILL] - sent_at[signal.SIGTERM] < 1.6  # a second grace would put it at ~2.0s
    assert process_group_is_dead(process.pid)


_SLEEPER = (sys.executable, "-c", "import time; time.sleep(60)")


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [communicate_or_kill, wait_or_kill])
async def test_a_bounded_wait_stops_the_child_and_raises_the_timeout(wait):
    process = await asyncio.create_subprocess_exec(*_SLEEPER, stdout=asyncio.subprocess.PIPE)
    with pytest.raises(asyncio.TimeoutError):
        await wait(process, timeout=0.2)
    assert process.returncode == -signal.SIGKILL


@pytest.mark.asyncio
@pytest.mark.parametrize("wait", [communicate_or_kill, wait_or_kill])
async def test_a_cancelled_bounded_wait_stops_the_child(wait):
    process = await asyncio.create_subprocess_exec(*_SLEEPER, stdout=asyncio.subprocess.PIPE)
    task = asyncio.ensure_future(wait(process, timeout=60))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.returncode == -signal.SIGKILL


@pytest.mark.asyncio
async def test_a_child_that_finishes_in_time_returns_its_result():
    pipes = {"stdin": asyncio.subprocess.PIPE, "stdout": asyncio.subprocess.PIPE}
    echo = "import sys; sys.stdout.write(sys.stdin.read())"
    process = await asyncio.create_subprocess_exec(sys.executable, "-c", echo, **pipes)
    out, _ = await communicate_or_kill(process, timeout=30, input=b"hello")
    assert (out, process.returncode) == (b"hello", 0)
    assert await wait_or_kill(process, timeout=30) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("group", [False, True])
async def test_a_child_that_may_not_be_signalled_still_reports_the_timeout(monkeypatch, group):
    """A ``sudo`` child runs as root: the refused signal is logged and must not replace the timeout (#23741)."""

    async def never(*_args, **_kwargs):
        await asyncio.sleep(60)

    refused = MagicMock(side_effect=PermissionError)
    process = MagicMock(pid=4242, returncode=None, communicate=never, wait=never, kill=refused)
    monkeypatch.setattr(subprocess_reap.os, "killpg", refused)
    log = MagicMock()
    monkeypatch.setattr(subprocess_reap, "logger", log)
    with pytest.raises(asyncio.TimeoutError):
        await communicate_or_kill(process, timeout=0.01, process_group=group, grace=0.01)
    refused.assert_called_once()
    assert "Not permitted to signal" in log.warning.call_args_list[0].args[0]


@pytest.mark.asyncio
async def test_a_group_id_that_means_every_process_is_refused(monkeypatch):
    killpg = MagicMock()
    monkeypatch.setattr(subprocess_reap.os, "killpg", killpg)
    with pytest.raises(ValueError):
        await kill_and_reap(MagicMock(pid=1, returncode=None), process_group=True)
    killpg.assert_not_called()
