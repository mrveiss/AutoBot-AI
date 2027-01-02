# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading the log files: rotation, private keys across lines, over-long lines, a line that fails (#24415)."""

from __future__ import annotations

import asyncio
import threading

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from services.log_forwarding.destination_config import level_rank
from services.log_forwarding.sources import FileTail, LogSources, _ContainerStreams, parse_log_line
from services.log_forwarding.text_guard import CUT_MARKER, KEY_OPEN_MARKER, MAX_LINE_BYTES

_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
_END = "-----END " + "PRIVATE KEY-----"
_BODY = "Ab3+" * 16  # a full line of base64, as a key's is
_LAST = "Qk9h"
_MASKED = REDACTED_PLACEHOLDER + KEY_OPEN_MARKER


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
    written = f"key follows {_BEGIN}\n{_BODY}\n{_BODY}\n{_END} done\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "old\n", written)

    assert _BODY not in " ".join(lines)
    assert lines[-2:] == ["done", "next"]


async def test_a_tail_that_starts_inside_a_private_key_hides_the_rest_of_it(tmp_path) -> None:
    before, after = f"{_BEGIN}\n{_BODY}\n", f"{_BODY}\n{_LAST}\n{_END}\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, before, after)

    assert lines == ["next"]


async def test_a_long_key_block_stays_masked_until_its_end(tmp_path) -> None:
    written = f"{_BEGIN}\n" + f"{_BODY}\n" * 300 + f"{_LAST}\n{_END}\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [_MASKED, "next"]


async def test_a_quoted_begin_marker_does_not_take_the_lines_after_it(tmp_path) -> None:
    written = f"missing {_BEGIN} header\ndone\nok\nserver started\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == ["missing " + _MASKED, "done", "ok", "server started"]


@pytest.mark.parametrize("word", ["done", "Done", "disk full"])
async def test_the_first_line_unlike_a_key_ends_the_block_and_is_forwarded(tmp_path, word: str) -> None:
    written = f"{_BEGIN}\n{_BODY}\n{word}\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [_MASKED, word]


async def test_armour_headers_and_the_empty_line_belong_to_the_block(tmp_path) -> None:
    headers = "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,0A1B\n\n"
    written = f"{_BEGIN}\n{headers}{_BODY}\n=Ab3d\n{_END}\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [_MASKED, "next"]


async def test_a_key_written_behind_log_prefixes_is_masked(tmp_path) -> None:
    prefix = "2027-01-01 12:00:00 - worker - INFO - "
    written = "".join(f"{prefix}{line}\n" for line in (_BEGIN, _BODY, _BODY, _LAST, _END, "next"))

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [prefix + _MASKED, prefix + "next"]


async def test_an_empty_line_behind_a_log_prefix_stays_in_the_block(tmp_path) -> None:
    prefix = "2027-01-01 12:00:00 - worker - INFO - "
    lines_written = (_BEGIN, "Proc-Type: 4,ENCRYPTED", "", _BODY, _END, "next")
    written = "".join(f"{prefix}{line}\n" for line in lines_written)

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [prefix + _MASKED, prefix + "next"]


async def test_a_start_after_a_quoted_begin_marker_forwards_the_next_line(tmp_path) -> None:
    before = f"see {_BEGIN}\nan ordinary line\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, before, "next\n")

    assert lines == ["next"]


async def test_one_container_stream_sends_only_new_lines_and_masks_from_the_earlier_ones() -> None:
    got: list = []
    asked: list = []
    earlier = ["2000-01-01T00:00:00.100000001Z old", f"2000-01-01T00:00:01.1Z {_BEGIN}"]
    later = [f"2999-01-01T00:00:00.1Z {_BODY}", f"2999-01-01T00:00:00.2Z {_END}", "2999-01-01T00:00:00.3Z next"]

    class _Stream(list):
        def close(self) -> None:
            return None

    class _Image:
        tags: list = []

    class _Container:
        id, name, image = "c" * 12, "autobot-x", _Image()

        def logs(self, **options):
            asked.append(options)
            return _Stream(f"{line}\n".encode() for line in earlier + later + ["unstamped line"])

    streams = _ContainerStreams(lambda message, *_rest: got.append(message))
    await asyncio.to_thread(streams._follow, _Container(), asyncio.get_running_loop(), threading.Event())

    assert got == ["next", "line"]
    assert len(asked) == 1 and asked[0]["follow"] and asked[0]["tail"] > 0


@pytest.mark.parametrize(
    ("line", "level"),
    [("x - INFO - the critical path", "Information"), ("x - CRITICAL - disk gone", "Fatal")],
)
async def test_the_level_a_line_is_written_with_decides(line: str, level: str) -> None:
    assert parse_log_line(line)[1] == level


@pytest.mark.parametrize("name", ["FATAL", "CRITICAL", "Fatal:", "[critical]"])
async def test_a_plain_text_fatal_line_is_fatal(name: str) -> None:
    assert level_rank(parse_log_line(f"app {name} disk gone")[1]) == level_rank("Fatal")


async def test_a_word_that_only_contains_a_level_name_is_not_fatal() -> None:
    assert parse_log_line("a non-critical retry")[1] == "Information"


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
    written = "a" * before_marker + f"{_BEGIN}\n{_BODY}\n{_END}\nnext\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert _BODY not in " ".join(lines) and lines[-1] == "next"
