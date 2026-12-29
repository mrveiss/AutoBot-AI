# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The live log of a process reads only what is new, and never inside the event loop (#24129)."""

from __future__ import annotations

import asyncio
import builtins
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import process_management
from api.process_management import _LogTail, get_process_logs, stream_process_logs

_TEXT = "first žurnāls\n"


def test_a_read_returns_only_what_was_added(tmp_path) -> None:
    log, tail = tmp_path / "run.log", _LogTail()
    log.write_bytes(b"one\n")
    assert tail.read_added(str(log)) == "one\n"
    assert tail.read_added(str(log)) == ""
    # What was read before is not looked at again, so changing it changes nothing.
    log.write_bytes(b"XXX\ntwo\n")
    assert tail.read_added(str(log)) == "two\n"
    assert tail.position == 8


@pytest.mark.parametrize("cut", range(1, len("ž…😀".encode("utf-8"))))
def test_a_character_cut_in_half_arrives_whole(tmp_path, cut: int) -> None:
    whole = "ž…😀".encode("utf-8")
    log, tail = tmp_path / "run.log", _LogTail()
    log.write_bytes(whole[:cut])
    first = tail.read_added(str(log))
    log.write_bytes(whole)
    assert first + tail.read_added(str(log)) + tail.finish() == "ž…😀"


def test_a_character_that_stays_cut_is_replaced_at_the_end(tmp_path) -> None:
    log, tail = tmp_path / "run.log", _LogTail()
    log.write_bytes("ž".encode("utf-8")[:1])
    assert tail.read_added(str(log)) == ""
    assert tail.finish() == "\N{REPLACEMENT CHARACTER}"


def test_a_large_log_comes_in_parts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(process_management, "_LOG_PART_MAX", 5)
    log, tail = tmp_path / "run.log", _LogTail()
    log.write_text("abcdžefg", encoding="utf-8")
    assert [tail.read_added(str(log)) for _ in range(3)] == ["abcd", "žefg", ""]


def test_a_file_that_is_gone_adds_nothing(tmp_path) -> None:
    assert _LogTail().read_added(str(tmp_path / "none.log")) == ""


@pytest.fixture
def log(tmp_path) -> Path:
    path = tmp_path / "run.log"
    path.write_text(_TEXT, encoding="utf-8")
    return path


@pytest.fixture
def readers(log, monkeypatch) -> list[int]:
    """The thread of every read of the log."""
    threads: list[int] = []
    real_open = builtins.open

    def noting_open(file, *args, **kwargs):
        if str(file) == str(log):
            threads.append(threading.get_ident())
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", noting_open)
    return threads


async def _text_of(answer) -> str:
    return "".join([part async for part in answer.body_iterator])


def _process(monkeypatch, *rounds: dict) -> None:
    service = MagicMock(get_process_status=AsyncMock(side_effect=rounds))
    monkeypatch.setattr(process_management, "_process_svc", service)


@pytest.mark.asyncio
async def test_the_live_log_sends_each_part_once_and_reads_in_a_thread(log, readers, monkeypatch) -> None:
    path = str(log)
    _process(monkeypatch, *({"status": status, "log_path": path} for status in ("running", "running", "completed")))
    monkeypatch.setattr(process_management, "enforce_ws_origin", AsyncMock(return_value=True))
    monkeypatch.setattr(process_management, "enforce_ws_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(process_management, "accept_websocket", AsyncMock())
    monkeypatch.setattr(process_management.TimingConstants, "SHORT_DELAY", 0)
    socket = AsyncMock()
    await stream_process_logs(socket, "p1")
    assert [call.args[0] for call in socket.send_text.await_args_list] == [_TEXT]
    socket.send_json.assert_awaited_once_with({"done": True, "status": "completed"})
    assert len(readers) == 4 and threading.get_ident() not in readers


@pytest.mark.asyncio
async def test_the_stored_log_is_read_in_a_thread(log, readers, monkeypatch) -> None:
    _process(monkeypatch, {"status": "completed", "log_path": str(log)})
    answer = await get_process_logs("p1", _admin=True)
    assert await _text_of(answer) == _TEXT
    assert len(readers) == 1 and threading.get_ident() not in readers


@pytest.mark.asyncio
@pytest.mark.parametrize("printed", [b"ok \xff\n", "ok ž".encode("utf-8")[:-1]])
async def test_output_that_is_no_text_is_still_shown(log, monkeypatch, printed: bytes) -> None:
    await asyncio.to_thread(log.write_bytes, printed)
    _process(monkeypatch, {"status": "running", "log_path": str(log)})
    answer = await get_process_logs("p1", _admin=True)
    assert (await _text_of(answer)).startswith("ok \N{REPLACEMENT CHARACTER}")


@pytest.mark.asyncio
async def test_a_log_that_still_grows_is_answered_up_to_where_it_was(log, monkeypatch) -> None:
    monkeypatch.setattr(process_management, "_LOG_PART_MAX", 6)
    await asyncio.to_thread(log.write_bytes, b"first\nsecond\n")
    size = await asyncio.to_thread(process_management._log_size, str(log))
    parts = process_management._log_parts(str(log), size)
    seen = [next(parts)]
    await asyncio.to_thread(log.write_bytes, b"first\nsecond\n" + b"later\n" * 100)
    assert seen + list(parts) == ["first\n", "second", "\nlater", ""]


def test_a_log_that_cannot_be_read_says_so(tmp_path) -> None:
    assert list(process_management._log_parts(str(tmp_path / "gone.log"), 5)) == ["Log file unavailable"]


def test_an_empty_log_is_an_empty_answer(tmp_path) -> None:
    (tmp_path / "run.log").touch()
    assert list(process_management._log_parts(str(tmp_path / "run.log"), 0)) == [""]
