# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The filesystem bridge's writes replace a file in one step, and its batch read is bounded (#22474)."""

import asyncio
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from api import filesystem_mcp as fs_mcp
from api.filesystem_mcp_io import _new_file_mode, replace_file


@pytest.fixture
def target(tmp_path):
    path = tmp_path / "kept.txt"
    path.write_text("before", encoding="utf-8")
    path.chmod(0o640)
    return path


@pytest.mark.asyncio
async def test_a_write_replaces_the_file_and_keeps_its_mode(target) -> None:
    await replace_file(str(target), "after\r\nline\n")

    assert target.stat().st_mode & 0o777 == 0o640
    assert sorted(os.listdir(target.parent)) == ["kept.txt"]
    with open(target, "rb") as written:  # read back after the awaits; CRLF is kept as given
        assert written.read() == b"after\r\nline\n"


@pytest.mark.asyncio
async def test_a_stopped_write_leaves_the_old_file_and_nothing_else(target) -> None:
    with patch("autobot_shared.generated_file_output.os.replace", side_effect=OSError("stopped")):
        with pytest.raises(OSError):
            await replace_file(str(target), "after")

    assert sorted(os.listdir(target.parent)) == ["kept.txt"]
    with open(target, encoding="utf-8") as kept:
        assert kept.read() == "before"


@pytest.mark.asyncio
async def test_a_file_that_may_not_be_written_is_refused(target) -> None:
    with patch("api.filesystem_mcp_io.os.access", return_value=False):
        with pytest.raises(PermissionError):
            await replace_file(str(target), "after")
    with pytest.raises(PermissionError):
        await replace_file(str(target.parent), "after")  # a folder is not a regular file


@pytest.mark.asyncio
async def test_a_new_file_follows_the_umask(tmp_path) -> None:
    with patch("api.filesystem_mcp_io._new_file_mode", return_value=0o660):
        await replace_file(str(tmp_path / "new.txt"), "x")

    assert (tmp_path / "new.txt").stat().st_mode & 0o777 == 0o660


def test_the_umask_is_read_without_setting_it(tmp_path) -> None:
    (tmp_path / "status").write_text("Name:\tx\nUmask:\t0027\n", encoding="utf-8")

    assert _new_file_mode(str(tmp_path / "status")) == 0o640
    assert _new_file_mode(str(tmp_path / "missing")) == 0o600


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_mcp, "ALLOWED_DIRECTORIES", [f"{tmp_path}/"])
    for name, size in (("a", 6), ("b", 6), ("c", 3)):
        (tmp_path / name).write_text("x" * size, encoding="utf-8")
    return [str(tmp_path / name) for name in ("a", "b", "c")]


@pytest.mark.asyncio
async def test_a_batch_read_stops_at_its_total_size(batch) -> None:
    results, errors = await fs_mcp._read_files_within(batch, 10)

    assert [item["path"] for item in results] == [batch[0], batch[2]]  # the second does not fit what is left
    assert [item["path"] for item in errors] == [batch[1]]


@pytest.mark.asyncio
async def test_a_file_that_grew_after_its_size_was_read_stays_within_the_batch(batch) -> None:
    with patch("api.filesystem_mcp_io.os.path.getsize", return_value=1):
        results, errors = await fs_mcp._read_files_within(batch, 4)

    assert results == []  # the first used up what the batch may read
    assert [item["path"] for item in errors] == batch


@pytest.mark.asyncio
async def test_a_file_that_is_no_text_counts_towards_the_batch(batch) -> None:
    await asyncio.to_thread(Path(batch[0]).write_bytes, b"\xff" * 6)

    results, errors = await fs_mcp._read_files_within(batch, 10)

    assert [item["path"] for item in results] == [batch[2]]
    assert [item["error"] for item in errors] == [
        "Not a UTF-8 text file",
        "Not read: a batch is limited to 10 bytes in total",
    ]


@pytest.mark.asyncio
async def test_a_batch_reads_no_file_outside_the_allowed_folders(batch, tmp_path_factory) -> None:
    outside = tmp_path_factory.mktemp("outside") / "d"
    await asyncio.to_thread(outside.write_text, "x", encoding="utf-8")

    results, errors = await fs_mcp._read_files_within([str(outside), batch[2]], 10)

    assert [item["path"] for item in results] == [batch[2]]
    assert errors == [{"path": str(outside), "error": "Access denied"}]
