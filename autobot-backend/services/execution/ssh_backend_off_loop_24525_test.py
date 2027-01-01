# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SSH connect, run and reads stay off the event loop, and code arrives unchanged (#24525)."""

import asyncio
import shlex
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.execution import ssh_backend
from services.execution.base_backend import ExecutionStatus

CODE = [
    "print(\"double\", 'single')",
    'echo "$HOME" $(id) ${x}',
    "echo `whoami`",
    r"printf 'a\\nb\\' \"c\"",
    "line one\nline two\n\ttabbed\n",
]


class _Channel:
    """A channel whose output arrives only when ``finish`` is set, or when it is closed."""

    def __init__(self, finish: threading.Event) -> None:
        self.finish = finish
        self.closed = threading.Event()
        self.threads: list[int] = []
        self.command = None

    def exec_command(self, command):
        self.threads.append(threading.get_ident())
        self.command = command

    def _read(self, data: bytes) -> bytes:
        while not (self.finish.is_set() or self.closed.wait(0.01)):
            pass
        return data

    def makefile(self, _mode):
        return SimpleNamespace(read=lambda: self._read(b"out"))

    def makefile_stderr(self, _mode):
        return SimpleNamespace(read=lambda: self._read(b""))

    def recv_exit_status(self):
        return 0

    def close(self):
        self.closed.set()


def _backend(monkeypatch, channel: _Channel, connect_threads: list):
    client = MagicMock()
    client.connect.side_effect = lambda *a, **k: connect_threads.append(threading.get_ident())
    client.get_transport.return_value.open_session.return_value = channel
    monkeypatch.setattr(ssh_backend, "paramiko", MagicMock())
    monkeypatch.setattr(ssh_backend, "SSHClient", lambda: client)
    monkeypatch.setattr(ssh_backend, "RejectPolicy", MagicMock(), raising=False)
    backend = ssh_backend.SSHBackend(hostname="host.invalid")
    return backend, client


def _task(limit: float = 5):
    return SimpleNamespace(task_id="t", language="bash", code="true", timeout_seconds=limit)


@pytest.mark.parametrize("code", CODE, ids=["quotes", "dollar", "backticks", "backslashes", "newlines"])
@pytest.mark.parametrize("language", ["python", "bash", "shell"])
def test_code_reaches_the_interpreter_unchanged(monkeypatch, code, language):
    backend, _ = _backend(monkeypatch, _Channel(threading.Event()), [])

    command = backend._prepare_command(SimpleNamespace(language=language, code=code))

    assert shlex.split(command) == ["python" if language == "python" else "bash", "-c", code]


@pytest.mark.asyncio
async def test_connect_and_run_do_not_hold_the_loop(monkeypatch):
    finish, connect_threads = threading.Event(), []
    channel = _Channel(finish)
    finish.set()
    backend, client = _backend(monkeypatch, channel, connect_threads)

    results = await asyncio.gather(backend._get_ssh_client(), backend._get_ssh_client())
    output = await backend._run_remote(client, "true", 5)

    assert results == [client, client] and len(connect_threads) == 1
    assert threading.get_ident() not in connect_threads + channel.threads
    assert output == ("out", "", 0) and channel.closed.is_set()


@pytest.mark.asyncio
async def test_a_command_over_its_time_limit_has_its_channel_closed(monkeypatch):
    channel = _Channel(threading.Event())
    backend, _ = _backend(monkeypatch, channel, [])
    monkeypatch.setattr(backend, "is_healthy", lambda: asyncio.sleep(0, result=True))

    result = await backend.execute(_task(limit=0.05))

    assert result.status == ExecutionStatus.TIMEOUT
    assert channel.closed.is_set()


@pytest.mark.asyncio
async def test_cancelling_closes_the_channel(monkeypatch):
    channel = _Channel(threading.Event())
    backend, client = _backend(monkeypatch, channel, [])

    running = asyncio.create_task(backend._run_remote(client, "sleep 60", 60))
    while channel.command is None:
        await asyncio.sleep(0.01)
    running.cancel()

    with pytest.raises(asyncio.CancelledError):
        await running
    assert channel.closed.is_set()


@pytest.mark.asyncio
async def test_a_connection_finished_after_the_caller_gave_up_is_closed(monkeypatch):
    started, release = threading.Event(), threading.Event()
    backend, client = _backend(monkeypatch, _Channel(threading.Event()), [])

    def _slow_connect(*_args, **_kwargs):
        started.set()
        release.wait(5)

    client.connect.side_effect = _slow_connect
    waiting = asyncio.create_task(backend._get_ssh_client())
    await asyncio.to_thread(started.wait, 5)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    client.close.assert_not_called()

    release.set()
    for _ in range(500):
        if client.close.called:
            break
        await asyncio.sleep(0.01)

    client.close.assert_called_once_with()
