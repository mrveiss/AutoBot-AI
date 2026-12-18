# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A call into a file that sorts after the caller is resolved by the first full index (#22985)."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("tree_sitter_python")

from services.knowledge.code_graph_records import find_callers  # noqa: E402
from services.knowledge.code_indexer import CodeIndexer  # noqa: E402

SOURCE = "src-a"
HELPER_ID = f"{SOURCE}:z_helpers.helper"


class _Collection:
    """In-memory collection: upsert, update (existing ids only, as ChromaDB does) and get(where=)."""

    def __init__(self) -> None:
        self.records: dict[str, dict] = {}
        self.updates = 0

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        self.records.update(zip(ids, metadatas))

    def update(self, ids, documents, metadatas) -> None:
        self.updates += 1
        self.records.update({i: m for i, m in zip(ids, metadatas) if i in self.records})

    def get(self, where=None, include=None, ids=None) -> dict:
        wanted = (where or {}).get("$and", [where] if where else [])
        hits = [
            (i, m)
            for i, m in self.records.items()
            if all(m.get(k) == (v["$eq"] if isinstance(v, dict) else v) for clause in wanted for k, v in clause.items())
            and (ids is None or i in ids)
        ]
        return {"ids": [i for i, _ in hits], "metadatas": [m for _, m in hits]}


def _write(root: Path, files: dict[str, bytes]) -> None:
    for relative, content in files.items():
        (root / relative).write_bytes(content)


def _indexer(collection: _Collection, tmp_path: Path) -> CodeIndexer:
    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(side_effect=lambda text: [float(len(text) % 7)] * 4)
    return CodeIndexer(
        collection=collection, embed_model=embed_model, source_id=SOURCE, cache_file=tmp_path / ".cache.json"
    )


@pytest.mark.asyncio
async def test_a_caller_that_sorts_before_its_target_is_resolved_on_the_first_index(tmp_path) -> None:
    """a_caller.py is visited before z_helpers.py: its call used to be written unresolved and stay so."""
    collection = _Collection()
    files = {
        "a_caller.py": b"def run() -> None:\n    helper()\n",
        "z_helpers.py": b"def helper() -> None:\n    pass\n",
    }
    await asyncio.to_thread(_write, tmp_path, files)

    result = await _indexer(collection, tmp_path).index_directory(str(tmp_path))

    callers = await find_callers(collection, target_id=HELPER_ID, source_id=SOURCE)
    assert [edge["caller_id"] for edge in callers] == [f"{SOURCE}:a_caller.run"]
    assert (result.resolved_edges, result.unresolved_edges) == (1, 0)
    assert collection.updates == 1


@pytest.mark.asyncio
async def test_a_call_that_stays_unresolved_is_counted_unresolved(tmp_path) -> None:
    """Control: a call to nothing the run defines is not claimed as resolved, so the counters stay honest."""
    collection = _Collection()
    await asyncio.to_thread(_write, tmp_path, {"a_caller.py": b"def run() -> None:\n    nowhere()\n"})

    result = await _indexer(collection, tmp_path).index_directory(str(tmp_path))

    assert (result.resolved_edges, result.unresolved_edges) == (0, 1)
    assert await find_callers(collection, target_id=HELPER_ID, source_id=SOURCE) == []
