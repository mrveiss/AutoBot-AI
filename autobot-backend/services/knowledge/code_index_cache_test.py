# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The hash cache: a discard is explained once per unforced run, and a save keeps other builds' entries (#23514)."""

import asyncio
import multiprocessing
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from services.knowledge.code_graph_prune_test import _indexer, _Store
from services.knowledge.code_index_cache import load_hash_cache, save_hash_cache
from services.knowledge.code_indexer_test import (
    SOURCE,
    _FakeCollection,
    _make_fake_indexer,
    _write_sources,
    requires_tree_sitter,
)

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


def _build_in_process(source_id: str, tmp_path: Path, both_loaded: Any, built: Any) -> None:
    """Index one source. Its first embed waits for the other process: both have loaded, neither has saved."""
    store = _Store()
    indexer = _indexer(store, tmp_path, source_id)
    indexer._cache_file = tmp_path / CACHE_NAME
    waiting = [both_loaded]

    def embed(text: str) -> list[float]:
        if waiting:
            waiting.pop().wait(timeout=30)
        return [1.0] * 4

    indexer._embed_model.get_text_embedding = MagicMock(side_effect=embed)
    asyncio.run(indexer.index_directory(str(tmp_path / source_id)))
    built.put((source_id, store.records, store.vectors))


@requires_tree_sitter
def test_two_processes_saving_different_sources_keep_both(tmp_path) -> None:
    """#23514 AC1/AC3: each backend worker builds its own source into the one shared cache file."""
    sources = ("src-one", "src-two")
    for source_id in sources:
        _write_sources(tmp_path / source_id, SOURCES)
    ctx = multiprocessing.get_context("fork")  # the children inherit the test's imports
    both_loaded, built = ctx.Barrier(len(sources)), ctx.Queue()
    workers = [ctx.Process(target=_build_in_process, args=(s, tmp_path, both_loaded, built)) for s in sources]
    for worker in workers:
        worker.start()
    results = [built.get(timeout=60) for _ in workers]
    for worker in workers:
        worker.join(timeout=60)

    for source_id, records, vectors in results:
        store = _Store()
        store.records, store.vectors = records, vectors
        indexer = _indexer(store, tmp_path, source_id)
        indexer._cache_file = tmp_path / CACHE_NAME
        result = asyncio.run(indexer.index_directory(str(tmp_path / source_id)))

        assert result.skipped == len(SOURCES)
        assert indexer._embed_model.get_text_embedding.call_count == 0


def test_a_save_of_the_same_source_wins_for_its_changes_and_loses_nothing_else(tmp_path) -> None:
    cache, log = tmp_path / CACHE_NAME, MagicMock()
    save_hash_cache(cache, {"s:a": "0", "s:gone": "0", "other:a": "0"}, {}, "v", log)
    first, _ = load_hash_cache(cache, "v", "s", log)
    second, _ = load_hash_cache(cache, "v", "s", log)

    save_hash_cache(cache, {**first, "s:a": "1", "s:b": "1"}, first, "v", log)
    newer = {key: value for key, value in second.items() if key != "s:gone"}
    save_hash_cache(cache, {**newer, "s:a": "2", "s:c": "2"}, second, "v", log)

    assert load_hash_cache(cache, "v", "s", log)[0] == {"s:a": "2", "s:b": "1", "s:c": "2", "other:a": "0"}
