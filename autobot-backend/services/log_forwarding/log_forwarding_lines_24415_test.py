# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading the log files: rotation, private keys across lines, over-long lines, a line that fails (#24415)."""

from __future__ import annotations

import asyncio

import pytest

from autobot_shared.eventually import eventually
from services.log_forwarding.sources import FileTail, LogSources
from services.log_forwarding.text_guard import CUT_MARKER, MAX_LINE_BYTES

_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
_END = "-----END " + "PRIVATE KEY-----"


def _append(path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(text)


def _read_all(tail: FileTail) -> list:
    lines = []
    for _ in range(8):
        lines += tail.read_lines()
    return lines


def _after_start(tmp_path, before: str, after: str) -> list:
    log = tmp_path / "backend.log"
    log.write_text(before, encoding="utf-8")
    tail = FileTail(log)
    tail.open()
    _append(log, after)
    lines = _read_all(tail)
    tail.close()
    return lines


async def test_no_line_is_lost_when_the_log_is_rotated(tmp_path) -> None:
    log, old = tmp_path / "backend.log", tmp_path / "backend.log.1"

    def _scenario() -> list:
        log.write_text("before the start\n", encoding="utf-8")
        tail = FileTail(log)
        tail.open()
        _append(log, "one\ntw")
        seen = tail.read_lines()
        _append(log, "o\nlast of the old\n")
        log.rename(old)
        log.write_text("first of the new\n", encoding="utf-8")
        seen += _read_all(tail)
        tail.close()
        return seen

    assert await asyncio.to_thread(_scenario) == ["one", "two", "last of the old", "first of the new"]


async def test_the_body_of_a_private_key_is_not_forwarded(tmp_path) -> None:
    body = "x" * 12
    written = f"key follows {_BEGIN}\n{body}\n{body}\n{_END} done\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "old\n", written)

    assert body not in " ".join(lines)
    assert lines[-2:] == ["done", "next"]


async def test_a_tail_that_starts_inside_a_private_key_hides_the_rest_of_it(tmp_path) -> None:
    body = "x" * 12

    lines = await asyncio.to_thread(_after_start, tmp_path, f"{_BEGIN}\n{body}\n", f"{body}\n{_END}\nnext\n")

    assert lines == ["next"]


async def test_a_key_that_never_ends_does_not_hide_the_log_for_good(tmp_path) -> None:
    written = f"{_BEGIN}\n" + "filler\n" * 300 + "still read\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines[-1] == "still read"


async def test_only_the_start_of_an_over_long_line_is_forwarded(tmp_path) -> None:
    secret = "y" * 12
    long_line = "start " + "a " * MAX_LINE_BYTES + f"password={secret}"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", long_line + "\nnext\n")

    assert len(lines) == 2 and lines[0].endswith(CUT_MARKER) and lines[1] == "next"
    assert secret not in lines[0]


async def test_a_line_that_cannot_be_handed_on_is_skipped_and_the_file_is_still_read(tmp_path) -> None:
    got: list = []

    def _emit(message: str, *_rest) -> None:
        if "bad" in message:
            raise RecursionError("too deep")
        got.append(message)

    sources = LogSources(_emit, logs_dir=tmp_path, containers=False)
    await sources.start()
    await asyncio.to_thread(_append, tmp_path / "backend.log", "bad\ngood\n")
    await eventually(lambda: got == ["good"])
    await sources.stop()

    assert sources.skipped == 1


async def test_the_first_line_after_an_over_long_unfinished_one_is_read(tmp_path) -> None:
    log = tmp_path / "backend.log"

    def _scenario() -> list:
        log.write_text("", encoding="utf-8")
        tail = FileTail(log)
        tail.open()
        _append(log, "a " * MAX_LINE_BYTES)
        seen = _read_all(tail)
        log.rename(tmp_path / "backend.log.1")
        log.write_text("first of the new\n", encoding="utf-8")
        seen += _read_all(tail)
        tail.close()
        return seen

    assert (await asyncio.to_thread(_scenario))[-1] == "first of the new"


@pytest.mark.parametrize("before_marker", [MAX_LINE_BYTES - 5, 2 * MAX_LINE_BYTES - 5], ids=["cut", "chunk-border"])
async def test_a_key_whose_marker_is_parted_is_still_hidden(tmp_path, before_marker: int) -> None:
    body = "x" * 12
    written = "a" * before_marker + f"{_BEGIN}\n{body}\n{_END}\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert body not in " ".join(lines) and lines[-1] == "next"
