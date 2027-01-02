# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A code-graph run reads, hashes and parses its files off the event loop (#22621)."""

import asyncio
import threading

import pytest

from autobot_shared.code_graph import SuffixIndexedIds
from services.knowledge import code_indexer
from services.knowledge.code_graph_prune_test import _indexer as _real_indexer
from services.knowledge.code_graph_prune_test import _Store, _tree
from services.knowledge.code_index_result import CodeIndexResult


def _indexer(cache):
    indexer = code_indexer.CodeIndexer.__new__(code_indexer.CodeIndexer)
    indexer._source_id, indexer._hash_cache, indexer._report_discard = "src-a", cache, None
    return indexer


def _source(root, name, text):
    path = root / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_skipping_an_unchanged_file_yields_to_the_loop(tmp_path):
    path = _source(tmp_path, "same.py", "x = 1\n")
    indexer = _indexer({})
    indexer._hash_cache[indexer._cache_key("same.py")] = indexer._compute_hash(str(path))
    turns = []
    asyncio.get_running_loop().call_soon(turns.append, "turn")
    result = CodeIndexResult()

    extracted = await indexer._extract_file(str(path), "same.py", ".py", False, result)

    assert extracted is None and result.skipped == 1
    assert turns == ["turn"]


@pytest.mark.asyncio
async def test_a_changed_file_is_parsed_off_the_loop_thread(tmp_path, monkeypatch):
    path = _source(tmp_path, "changed.py", "x = 2\n")
    parsed_on = []

    def extract(rel_path, content, source_id):
        parsed_on.append(threading.current_thread())
        return {"nodes": [], "edges": []}

    monkeypatch.setitem(code_indexer._EXTRACTORS, ".py", extract)

    extracted = await _indexer({})._extract_file(str(path), "changed.py", ".py", False, CodeIndexResult())

    assert extracted["nodes"] == []
    assert parsed_on and parsed_on[0] is not threading.current_thread()


class _OnePage:
    """A collection holding one function node, answered in a single short page."""

    def get(self, **kwargs):
        return {"ids": ["src-a:mod.run"], "metadatas": [{"node_kind": "function"}]}


@pytest.mark.asyncio
async def test_the_ids_seeded_from_the_collection_are_indexed_by_name():
    indexer = _indexer({})
    indexer._collection = _OnePage()

    seeded = await indexer._seed_known_ids_from_collection()

    assert type(seeded) is SuffixIndexedIds
    assert seeded.named("run") == {"src-a:mod.run"}


@pytest.mark.asyncio
async def test_a_file_changed_while_it_is_parsed_is_indexed_again(tmp_path, monkeypatch):
    pytest.importorskip("tree_sitter_python", reason="tree-sitter-python not installed")
    store, root = _Store(), await _tree(tmp_path, {"a.py": "def first():\n    pass\n"})
    extract = code_indexer._EXTRACTORS[".py"]

    def edit_after_reading(rel_path, content, source_id):
        (root / rel_path).write_text("def second():\n    pass\n", encoding="utf-8")
        return extract(rel_path, content, source_id)

    monkeypatch.setitem(code_indexer._EXTRACTORS, ".py", edit_after_reading)
    await _real_indexer(store, tmp_path).index_directory(str(root))
    monkeypatch.setitem(code_indexer._EXTRACTORS, ".py", extract)

    again = await _real_indexer(store, tmp_path).index_directory(str(root))

    assert again.skipped == 0
    assert any(record_id.endswith("second") for record_id in store.records)
