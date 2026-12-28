# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A directory run saves its hash cache now and then, a changed embedding model is noticed, and an unchanged
stored file writes nothing (#23514)."""

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services.knowledge import code_graph_embeddings, code_index_cache, code_indexer
from services.knowledge.code_graph_provenance import provenance_id
from services.knowledge.code_graph_prune_test import _indexer, _Store, _tree
from services.knowledge.code_graph_records import WriteFenced

pytest.importorskip("tree_sitter_python", reason="tree-sitter-python not installed")

SOURCE = "src-a"
FIVE = {f"{name}.py": f"def {name}_fn():\n    pass\n" for name in "abcde"}
CALLING = {"a.py": "def helper():\n    pass\n\n\ndef run():\n    helper()\n"}


def _count_saves(monkeypatch) -> MagicMock:
    saves = MagicMock(wraps=code_indexer.save_hash_cache)
    monkeypatch.setattr(code_indexer, "save_hash_cache", saves)
    return saves


async def _cached_files(tmp_path: Path) -> set[str]:
    """The files whose hash is on disk."""
    text = await asyncio.to_thread((tmp_path / f"cache-{SOURCE}.json").read_text, encoding="utf-8")
    return {key.split(":", 1)[1] for key in json.loads(text) if key.startswith(f"{SOURCE}:")}


def _stopping_at(indexer, write_number: int, error: type[BaseException]) -> None:
    writes: list[int] = []

    async def lease() -> None:
        writes.append(1)
        if len(writes) == write_number:
            raise error()

    indexer._lease = lease


def _named(indexer, model_name: str):
    indexer._embed_model.model_name = model_name
    return indexer


@pytest.mark.parametrize(("every", "saves_expected"), [(50, 1), (2, 3)], ids=["once-at-the-end", "every-two-files"])
async def test_a_directory_run_saves_in_batches_not_per_file(tmp_path, monkeypatch, every, saves_expected) -> None:
    monkeypatch.setattr(code_index_cache, "SAVE_EVERY_FILES", every)
    monkeypatch.setattr(code_index_cache, "SAVE_EVERY_SECONDS", 10**6)  # a slow machine must not add a save
    saves = _count_saves(monkeypatch)
    root = await _tree(tmp_path, FIVE)

    await _indexer(_Store(), tmp_path).index_directory(str(root))

    assert saves.call_count == saves_expected
    assert await _cached_files(tmp_path) == set(FIVE)


@pytest.mark.parametrize("error", [asyncio.CancelledError, WriteFenced], ids=["cancelled", "claim-lost"])
async def test_a_stopped_run_saves_the_finished_files_once(tmp_path, monkeypatch, error) -> None:
    saves = _count_saves(monkeypatch)
    root = await _tree(tmp_path, FIVE)
    indexer = _indexer(_Store(), tmp_path)
    _stopping_at(indexer, 3, error)  # a.py and b.py are written, c.py is not

    with pytest.raises(error):
        await indexer.index_directory(str(root))

    assert saves.call_count == 1
    assert await _cached_files(tmp_path) == {"a.py", "b.py"}


async def test_dropping_the_hashes_of_a_stopped_run_saves_once(tmp_path, monkeypatch) -> None:
    saves = _count_saves(monkeypatch)
    files = {
        "a.py": "def a_fn():\n    print()\n",
        "b.py": "def b_fn():\n    print()\n",
        "c.py": "def c_fn():\n    pass\n",
    }
    root = await _tree(tmp_path, files)
    indexer = _indexer(_Store(), tmp_path)
    _stopping_at(indexer, 5, asyncio.CancelledError)  # a node and an edge each for a.py and b.py, then c.py

    with pytest.raises(asyncio.CancelledError):
        await indexer.index_directory(str(root))

    assert saves.call_count == 1
    assert await _cached_files(tmp_path) == set()


async def test_a_changed_model_embeds_everything_again_and_is_recorded(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    await _named(_indexer(store, tmp_path), "model-one").index_directory(str(root))

    changed = await _named(_indexer(store, tmp_path), "model-two").index_directory(str(root))
    again = await _named(_indexer(store, tmp_path), "model-two").index_directory(str(root))

    assert (changed.embedded, changed.reused, changed.skipped) == (2, 0, 0)
    assert (again.embedded, again.skipped) == (0, 1)
    assert store.records[provenance_id(SOURCE)][1]["embedding_model"] == "model-two"


async def test_a_graph_with_no_model_name_is_taken_as_the_current_model(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    await _indexer(store, tmp_path).index_directory(str(root))  # nothing records a name

    result = await _named(_indexer(store, tmp_path), "model-one").index_directory(str(root))

    assert (result.embedded, result.skipped) == (0, 1)
    assert store.records[provenance_id(SOURCE)][1]["embedding_model"] == "model-one"


async def test_an_interrupted_re_embed_does_not_reuse_old_vectors_when_resumed(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, FIVE)
    await _named(_indexer(store, tmp_path), "model-one").index_directory(str(root))
    stopped = _named(_indexer(store, tmp_path), "model-two")
    _stopping_at(stopped, 3, asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await stopped.index_directory(str(root))

    result = await _named(_indexer(store, tmp_path), "model-two").index_directory(str(root))

    assert (result.skipped, result.embedded, result.reused) == (2, 3, 0)


@pytest.mark.parametrize(
    "batch",
    [MagicMock(side_effect=RuntimeError("batch refused")), MagicMock(return_value=[[1.0] * 4])],
    ids=["batch-fails", "batch-too-short"],
)
async def test_a_bad_batch_answer_falls_back_to_one_call_per_text(tmp_path, batch) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    indexer = _indexer(store, tmp_path)
    indexer._embed_model.get_text_embedding_batch = batch

    result = await indexer.index_directory(str(root))

    texts = [call.args[0] for call in indexer._embed_model.get_text_embedding.call_args_list]
    assert sum(text.startswith("FUNCTION") for text in texts) == 2
    assert (result.success, result.failed) == (2, 0)


async def test_stored_vectors_that_cannot_be_read_are_embedded_again(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    await _indexer(store, tmp_path).index_directory(str(root))
    await asyncio.to_thread((tmp_path / f"cache-{SOURCE}.json").unlink)
    read = store.get

    def get(**kwargs):
        if "embeddings" in (kwargs.get("include") or []):
            raise ConnectionError("Server disconnected")
        return read(**kwargs)

    store.get = get

    result = await _indexer(store, tmp_path).index_directory(str(root))

    assert (result.embedded, result.reused, result.failed) == (2, 0, 0)


async def test_an_unchanged_stored_file_writes_no_node_and_no_edge(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    await _indexer(store, tmp_path).index_directory(str(root))
    await asyncio.to_thread((tmp_path / f"cache-{SOURCE}.json").unlink)  # the file is read again
    store.upsert = MagicMock(wraps=store.upsert)
    store.update = MagicMock(wraps=store.update)

    result = await _indexer(store, tmp_path).index_directory(str(root))

    assert (result.skipped, result.reused) == (0, 2)
    assert (store.upsert.call_count, store.update.call_count) == (0, 0)


async def test_stored_vectors_are_read_in_slices(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(code_graph_embeddings, "EMBEDDING_PAGE_SIZE", 3)
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "".join(f"def f{n}():\n    pass\n\n\n" for n in range(10))})
    store.get = MagicMock(wraps=store.get)

    await _indexer(store, tmp_path).index_directory(str(root))

    reads = [call.kwargs for call in store.get.call_args_list if "embeddings" in (call.kwargs.get("include") or [])]
    assert [len(read["ids"]) for read in reads] == [3, 3, 3, 1]


async def test_a_cancel_during_the_save_still_takes_the_dropped_hash_off_disk(tmp_path, monkeypatch) -> None:
    """a.py starts with a fingerprint and no hash; the paced save writes its hash just as the run is cancelled."""
    store, root = _Store(), await _tree(tmp_path, {"a.py": "def a_fn():\n    print()\n"})
    await _indexer(store, tmp_path).index_directory(str(root))
    cache = tmp_path / f"cache-{SOURCE}.json"
    entries = json.loads(await asyncio.to_thread(cache.read_text, encoding="utf-8"))
    del entries[f"{SOURCE}:a.py"]
    await asyncio.to_thread(cache.write_text, json.dumps(entries), encoding="utf-8")
    monkeypatch.setattr(code_index_cache, "SAVE_EVERY_FILES", 1)
    loop, runs = asyncio.get_running_loop(), []
    cancelled, real_save = threading.Event(), code_indexer.save_hash_cache

    def cancel() -> None:
        runs[0].cancel()
        cancelled.set()

    def save_then_cancel(*args):
        saved = real_save(*args)
        if threading.current_thread() is not threading.main_thread() and not cancelled.is_set():
            loop.call_soon_threadsafe(cancel)
            cancelled.wait(timeout=10)
        return saved

    monkeypatch.setattr(code_indexer, "save_hash_cache", save_then_cancel)

    runs.append(asyncio.create_task(_indexer(store, tmp_path).index_directory(str(root))))
    with pytest.raises(asyncio.CancelledError):
        await runs[0]

    assert cancelled.is_set()
    assert await _cached_files(tmp_path) == set()


def _failing_on(indexer, name: str):
    def embed(text: str) -> list[float]:
        if name in text:
            raise RuntimeError("embedding failed")
        return [1.0] * 4

    indexer._embed_model.get_text_embedding = MagicMock(side_effect=embed)
    return indexer


async def test_losing_the_cache_during_a_re_embed_detects_the_model_change_again(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, FIVE)
    await _named(_indexer(store, tmp_path), "model-one").index_directory(str(root))
    failing = _failing_on(_named(_indexer(store, tmp_path), "model-two"), "c_fn")
    await failing.index_directory(str(root))
    assert store.records[provenance_id(SOURCE)][1]["embedding_model"] == "model-one"
    await asyncio.to_thread((tmp_path / f"cache-{SOURCE}.json").unlink)

    result = await _named(_indexer(store, tmp_path), "model-two").index_directory(str(root))

    assert (result.embedded, result.reused) == (5, 0)
    assert store.records[provenance_id(SOURCE)][1]["embedding_model"] == "model-two"


async def test_a_walk_that_finds_no_files_does_not_end_a_re_embed(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, CALLING)
    await _named(_indexer(store, tmp_path), "model-one").index_directory(str(root))
    empty = tmp_path / "unreadable"
    await asyncio.to_thread(empty.mkdir)
    await _named(_indexer(store, tmp_path), "model-two").index_directory(str(empty))

    result = await _named(_indexer(store, tmp_path), "model-two").index_directory(str(root))

    assert (result.embedded, result.reused) == (2, 0)
