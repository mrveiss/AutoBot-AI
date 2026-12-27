# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A unit whose embedded text the graph already holds is not embedded again (#23514)."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from services.knowledge.code_graph_prune_test import _indexer, _Store, _tree
from services.knowledge.code_index_cache import CACHE_VERSION_KEY

pytest.importorskip("tree_sitter_python", reason="tree-sitter-python not installed")


def _functions(*names: str) -> str:
    return "".join(f"def {name}():\n    pass\n\n\n" for name in names)


TEN = [f"f{number}" for number in range(10)]


def _embeds(indexer) -> int:
    """Texts sent to the model, one at a time or in a batch."""
    model = indexer._embed_model
    batched = sum(len(call.args[0]) for call in model.get_text_embedding_batch.call_args_list)
    return model.get_text_embedding.call_count + batched


def _batching(indexer):
    indexer._embed_model.get_text_embedding_batch = MagicMock(side_effect=lambda texts: [[1.0] * 4 for _ in texts])
    return indexer


async def _built(tmp_path: Path, files: dict[str, str]) -> tuple[_Store, Path]:
    store, root = _Store(), await _tree(tmp_path, files)
    await _batching(_indexer(store, tmp_path)).index_directory(str(root))
    return store, root


async def test_the_nodes_of_a_file_go_to_the_model_in_one_batch(tmp_path) -> None:
    store, root = _Store(), await _tree(tmp_path, {"a.py": _functions(*TEN)})
    indexer = _batching(_indexer(store, tmp_path))

    result = await indexer.index_directory(str(root))

    assert indexer._embed_model.get_text_embedding_batch.call_count == 1
    assert (result.embedded, result.reused) == (10, 0)


@pytest.mark.parametrize(
    "source",
    [_functions(*TEN[:-1], "renamed"), "import os\n" + _functions(*TEN, "eleventh")],
    ids=["one-renamed", "lines-moved-and-one-added"],
)
async def test_a_changed_file_embeds_only_the_unit_whose_text_changed(tmp_path, source) -> None:
    store, root = await _built(tmp_path, {"a.py": _functions(*TEN)})
    await asyncio.to_thread((root / "a.py").write_text, source, encoding="utf-8")
    indexer = _batching(_indexer(store, tmp_path))

    await indexer.index_directory(str(root))

    assert _embeds(indexer) == 1


async def test_a_discarded_cache_embeds_nothing_and_keeps_the_count(tmp_path) -> None:
    """A version change drops every cached hash: the files are read again, their stored vectors are kept."""
    store, root = await _built(tmp_path, {"a.py": _functions(*TEN), "b.py": _functions("other")})
    cache = tmp_path / "cache-src-a.json"
    text = await asyncio.to_thread(cache.read_text, encoding="utf-8")
    assert CACHE_VERSION_KEY in text
    await asyncio.to_thread(cache.write_text, text.replace("policy=", "policy=0"), encoding="utf-8")
    count, indexer = store.count(), _batching(_indexer(store, tmp_path))

    result = await indexer.index_directory(str(root))

    assert (_embeds(indexer), result.skipped, store.count()) == (0, 0, count)
    assert result.reused == 11


async def test_a_forced_run_embeds_every_unit(tmp_path) -> None:
    store, root = await _built(tmp_path, {"a.py": _functions(*TEN)})
    indexer = _batching(_indexer(store, tmp_path))

    await indexer.index_directory(str(root), force=True)

    assert _embeds(indexer) == 10


async def test_an_interrupted_run_continues_where_it_stopped(tmp_path) -> None:
    """a.py has a call that stays unresolved, so a cancelled run owes it a late pass, which costs no embedding."""
    files = {"a.py": "def first():\n    print()\n", "b.py": _functions("second"), "c.py": _functions("third")}
    store, root = _Store(), await _tree(tmp_path, files)
    stopped, writes = _indexer(store, tmp_path), []

    async def lease() -> None:
        writes.append(1)
        if len(writes) == 4:  # a.py's node and edge and b.py's node are written; c.py's node is not
            raise asyncio.CancelledError

    stopped._lease = lease
    with pytest.raises(asyncio.CancelledError):
        await stopped.index_directory(str(root))
    indexer = _indexer(store, tmp_path)

    result = await indexer.index_directory(str(root))

    embedded = [call.args[0].split()[1] for call in indexer._embed_model.get_text_embedding.call_args_list]
    assert embedded[0] == "third"  # where the run stopped
    assert not {"first", "second"} & set(embedded)
    assert result.skipped == 1  # b.py; a.py is read again for its late pass


async def test_a_recreated_collection_is_refilled_although_the_cache_survived(tmp_path) -> None:
    _, root = await _built(tmp_path, {"a.py": _functions(*TEN)})
    recreated = _Store()
    indexer = _batching(_indexer(recreated, tmp_path))

    with patch("services.knowledge.code_indexer.logger") as log:
        result = await indexer.index_directory(str(root))

    assert (result.embedded, result.reused, result.skipped) == (10, 0, 0)
    assert len(recreated.ids_of("src-a")) >= 10
    assert any("holds no nodes" in call.args[0] for call in log.warning.call_args_list)


async def test_a_collection_that_cannot_be_checked_keeps_the_cache(tmp_path) -> None:
    store, root = await _built(tmp_path, {"a.py": _functions("kept")})
    read = store.get

    def get(**kwargs):
        if kwargs.get("limit") == 1:
            raise ConnectionError("Server disconnected")
        return read(**kwargs)

    store.get = get
    indexer = _indexer(store, tmp_path)

    result = await indexer.index_directory(str(root))

    assert (result.skipped, indexer._embed_model.get_text_embedding.call_count) == (1, 0)
