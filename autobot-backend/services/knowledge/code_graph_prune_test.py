# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code graph prunes the records it no longer produces, and a re-index of an unchanged source embeds nothing."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from services.knowledge.code_graph_provenance import provenance_id
from services.knowledge.code_graph_prune import delete_source_graph
from services.knowledge.code_indexer import CodeIndexer

pytest.importorskip("tree_sitter_python", reason="tree-sitter-python not installed")

SOURCE = "src-a"
OTHER = "src-b"
LEGACY_ID = "pkg.b.legacy"


def _matches(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_matches(meta, clause) for clause in where["$and"])
    return all(meta.get(key) == (val["$eq"] if isinstance(val, dict) else val) for key, val in where.items())


class _Store:
    """In-memory collection with ChromaDB's upsert, update, get(ids/where) and delete semantics."""

    def __init__(self) -> None:
        self.records: dict[str, tuple[str | None, dict]] = {}

    def count(self) -> int:
        return len(self.records)

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        for rid, doc, meta in zip(ids, documents, metadatas):
            self.records[rid] = (doc, meta)

    def update(self, ids, metadatas, documents=None) -> None:
        for rid, meta in zip(ids, metadatas):
            if rid in self.records:
                self.records[rid] = (self.records[rid][0], meta)

    def delete(self, ids) -> None:
        for rid in ids:
            self.records.pop(rid, None)

    def get(self, ids=None, where=None, include=None) -> dict:
        hits = [(rid, v) for rid, v in self.records.items() if (ids is None or rid in ids) and _matches(v[1], where)]
        return {"ids": [r for r, _ in hits], "documents": [v[0] for _, v in hits], "metadatas": [v[1] for _, v in hits]}

    def ids_of(self, source_id: str) -> set[str]:
        return {rid for rid, (_, meta) in self.records.items() if meta.get("source_id") == source_id}


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(content, encoding="utf-8")


def _indexer(store: _Store, tmp_path: Path, source_id: str = SOURCE) -> CodeIndexer:
    embed = MagicMock()
    embed.get_text_embedding = MagicMock(side_effect=lambda text: [float(len(text) % 7)] * 4)
    return CodeIndexer(
        collection=store, embed_model=embed, source_id=source_id, cache_file=tmp_path / f"cache-{source_id}.json"
    )


async def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "tree"
    await asyncio.to_thread(_write, root, files)
    return root


async def test_indexing_the_same_source_twice_keeps_the_count_and_embeds_nothing(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def helper():\n    pass\n\n\ndef run():\n    helper()\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    count, embeds = store.count(), indexer._embed_model.get_text_embedding.call_count
    assert embeds > 0

    await indexer.index_directory(str(root))

    assert store.count() == count
    assert indexer._embed_model.get_text_embedding.call_count == embeds


async def test_a_renamed_function_loses_its_old_id_on_reindex(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def old_name():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    assert f"{SOURCE}:a.old_name" in store.records

    await asyncio.to_thread(_write, root, {"a.py": "def new_name():\n    pass\n"})
    await indexer.index_directory(str(root))

    assert f"{SOURCE}:a.old_name" not in store.records
    assert f"{SOURCE}:a.new_name" in store.records


async def test_a_removed_call_loses_its_edge_and_keeps_the_function(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def helper():\n    pass\n\n\ndef run():\n    helper()\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    edge = f"edge::{SOURCE}:a.run::helper"
    assert edge in store.records

    await asyncio.to_thread(_write, root, {"a.py": "def helper():\n    pass\n\n\ndef run():\n    pass\n"})
    await indexer.index_directory(str(root))

    assert edge not in store.records
    assert f"{SOURCE}:a.run" in store.records


async def test_a_deleted_file_loses_its_records_and_nothing_else_is_touched(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n", "b.py": "def gone():\n    pass\n"})
    store.records[LEGACY_ID] = (None, {"record_type": "node", "node_kind": "function", "source_path": "b.py"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    assert f"{SOURCE}:b.gone" in store.records

    await asyncio.to_thread((root / "b.py").unlink)
    await indexer.index_directory(str(root))

    assert f"{SOURCE}:b.gone" not in store.records
    assert f"{SOURCE}:a.keep" in store.records
    assert provenance_id(SOURCE) in store.records, "the provenance record is never pruned"
    assert LEGACY_ID in store.records, "a legacy unscoped row is owned by the approval-gated cleanup"


async def test_deleting_a_source_removes_its_graph_and_leaves_the_other_sources_graph(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def helper():\n    pass\n\n\ndef run():\n    helper()\n"})
    await _indexer(store, tmp_path, SOURCE).index_directory(str(root))
    await _indexer(store, tmp_path, OTHER).index_directory(str(root))
    other_before = store.ids_of(OTHER)
    assert store.ids_of(SOURCE) and other_before

    removed = await delete_source_graph(store, SOURCE)

    assert removed > 0
    assert store.ids_of(SOURCE) == set()
    assert store.ids_of(OTHER) == other_before
