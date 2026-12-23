# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A discarded hash cache is explained once per run, and never to a forced one (#23514)."""

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from services.knowledge.code_indexer_test import SOURCE, _FakeCollection, _make_fake_indexer, _write_sources

SOURCES = {"a.py": b"def a() -> None:\n    pass\n", "b.py": b"def b() -> None:\n    pass\n"}
CACHE_NAME = ".cache.json"  # where _make_fake_indexer looks


async def _cache_warnings_of_one_run(tmp_path: Path, force: bool = False) -> list[tuple]:
    """The arguments of every hash-cache warning from building an indexer and indexing a two-file tree."""
    root = tmp_path / "root"
    await asyncio.to_thread(_write_sources, root, SOURCES)
    with patch("services.knowledge.code_indexer.logger") as log:
        indexer = _make_fake_indexer(_FakeCollection(), tmp_path)
        await indexer.index_directory(str(root), force=force)  # the second load, under the cache lock
    return [c.args[1:] for c in log.warning.call_args_list if "hash cache" in c.args[0]]


@pytest.mark.parametrize(
    ("content", "reason"),
    [(None, "missing"), ("directory", "unreadable"), (b"{not json", "malformed"), (b"[1]", "malformed")],
)
async def test_a_discarded_hash_cache_is_logged_once_with_source_and_reason(tmp_path, content, reason) -> None:
    """#23514 AC3: the run embeds every file, so the log has to say why, once."""
    if content == "directory":
        (tmp_path / CACHE_NAME).mkdir()  # exists, and reading it raises OSError
    elif content is not None:
        await asyncio.to_thread((tmp_path / CACHE_NAME).write_bytes, content)

    assert await _cache_warnings_of_one_run(tmp_path) == [(reason, SOURCE)]


async def test_a_valid_hash_cache_is_never_warned_about(tmp_path) -> None:
    _make_fake_indexer(_FakeCollection(), tmp_path)._save_cache()

    assert await _cache_warnings_of_one_run(tmp_path) == []


async def test_a_forced_run_does_not_blame_the_cache(tmp_path) -> None:
    """``force`` embeds every file whatever the cache holds."""
    assert await _cache_warnings_of_one_run(tmp_path, force=True) == []


async def test_a_single_file_run_that_loads_once_still_warns(tmp_path) -> None:
    await asyncio.to_thread(_write_sources, tmp_path, SOURCES)
    with patch("services.knowledge.code_indexer.logger") as log:
        indexer = _make_fake_indexer(_FakeCollection(), tmp_path)
        for name in SOURCES:
            await indexer.index_file(str(tmp_path / name), root_dir=str(tmp_path))

    assert [c.args[1:] for c in log.warning.call_args_list if "hash cache" in c.args[0]] == [("missing", SOURCE)]
