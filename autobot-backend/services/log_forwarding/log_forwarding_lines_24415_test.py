# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading the log files: rotation, private keys across lines, over-long lines, a line that fails (#24415)."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timezone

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


async def test_a_container_stream_in_pieces_sends_each_new_line_once() -> None:
    got: list = []
    asked: list = []
    lines = [
        "2026-12-31T23:59:59.100000001Z old",
        f"2026-12-31T23:59:59.2Z {_BEGIN}",
        f"2027-01-01T00:00:05.1Z {_BODY}",
        f"2027-01-01T00:00:05.2Z {_END}",
        "2027-01-01T00:00:05.3Z written before this attach",
        "unstamped line",
    ]

    class _Stream(list):
        def close(self) -> None:
            return None

    class _Image:
        tags: list = []

    class _Container:
        id, name, image = "c" * 12, "autobot-x", _Image()

        def logs(self, **options):
            asked.append(options)
            whole = "".join(f"{line}\n" for line in lines).encode()
            first_two = whole.index(b"\n", whole.index(b"\n") + 1) + 1
            return _Stream([whole[:first_two], *(bytes([byte]) for byte in whole[first_two:])])

    streams = _ContainerStreams(lambda message, *_rest: got.append(message))
    streams._started = datetime(2027, 1, 1, tzinfo=timezone.utc)
    loop = asyncio.get_running_loop()
    await asyncio.to_thread(streams._follow, _Container(), loop, threading.Event())

    assert got == ["written before this attach", "unstamped line"]
    assert asked[0]["follow"] and asked[0]["tail"] > 0

    got.clear()
    lines[-1] = "2027-01-01T00:00:06Z after a restart of the container"
    await asyncio.to_thread(streams._follow, _Container(), loop, threading.Event())

    assert got == ["after a restart of the container"]


@pytest.mark.parametrize("prefix", ["", "2027-01-01 12:00:00 INFO worker: ", "Jan  1 12:00:00 host app[1]: "])
async def test_key_lines_after_another_writers_line_stay_masked(tmp_path, prefix: str) -> None:
    other = "2027-01-01 12:00:00 - other - INFO - tick"
    rest = (f"{prefix}{line}" for line in (_BODY, _BODY, _LAST))
    written = "\n".join((_BEGIN, _BODY, other, *rest, _END, "done", "next", ""))

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [_MASKED, other, "done", "next"]


async def test_key_lines_after_an_empty_json_message_stay_masked(tmp_path) -> None:
    messages = (_BEGIN, "Proc-Type: 4,ENCRYPTED", "", _BODY, _BODY, _END)
    written = "".join(json.dumps({"message": message}) + "\n" for message in messages) + "next\n"

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert _BODY not in " ".join(lines) and json.dumps({"message": ""}) in lines and lines[-1] == "next"


async def test_ordinary_lines_after_an_interrupted_block_are_forwarded(tmp_path) -> None:
    ordinary = [
        "commit " + "0a1b2c3d" * 5 + " merged",
        "0a1b2c3d" * 5,
        "/srv/data/services/log/forwarding/workers/python3/queue/handlers",
        "the digest is " + _BODY + " here",
    ]
    written = "\n".join((_BEGIN, "tick", *ordinary, ""))

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines == [_MASKED, "tick", *ordinary]


async def test_the_watch_after_an_interrupted_block_ends_after_200_lines(tmp_path) -> None:
    written = "\n".join((_BEGIN, "tick", *["tick"] * 199, _BODY, _BODY, ""))

    lines = await asyncio.to_thread(_after_start, tmp_path, "", written)

    assert lines.count(_BODY) == 1 and lines[-1] == _BODY


@pytest.mark.parametrize(
    ("line", "level"),
    [
        ("x - INFO - the critical path", "Information"),
        ("x - CRITICAL - disk gone", "Fatal"),
        ("INFO loaded 3 critical alert rules", "Information"),
        ("Backup FAILED, rerun with LOG_LEVEL=DEBUG", "Error"),
        ("2027-01-01 12:00:00,123 - a.b - WARNING - an error ahead", "Warning"),
        ("[2027-01-01 12:00:00 +0000] [123] [INFO] failed logins: 0", "Information"),
        ("INFO:     failed logins: 0", "Information"),
        ("INFO 2027-01-01 12:00:00 failed logins: 0", "Information"),
        ("1:M 01 Jan 2027 12:00:00.000 # WARNING an error ahead", "Warning"),
    ],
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
