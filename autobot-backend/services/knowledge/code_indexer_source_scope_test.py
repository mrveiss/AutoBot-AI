# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every code-graph record carries its registry source, and node ids are namespaced per source (#21010)."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("tree_sitter_python")

from services.knowledge.code_graph_records import find_callers  # noqa: E402
from services.knowledge.code_indexer import CodeIndexer  # noqa: E402

SOURCE = "src-a"
OTHER_SOURCE = "src-b"
SIMPLE_PYTHON = b"def greet(name):\n    return name\n"


def _n(path_id: str, source_id: str = SOURCE) -> str:
    """The persisted node id of a module-path id: ``<source>:<module path>`` (#21010)."""
    return f"{source_id}:{path_id}"


def _write_sources(root: Path, files: dict[str, bytes]) -> None:
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


class _FakeCollection:
    """In-memory collection with real upsert and ``get(where=)`` semantics (equality, ``$eq``, ``$and``)."""

    def __init__(self) -> None:
        self._records: dict[str, dict] = {}

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        self._records.update(zip(ids, metadatas))

    def update(self, ids, metadatas, documents=None) -> None:
        """ChromaDB's update: rewrites ids already stored and silently drops unknown ones (#22985 late pass)."""
        self._records.update({i: m for i, m in zip(ids, metadatas) if i in self._records})

    def delete(self, ids) -> None:
        """ChromaDB's delete by id: the prune of records a re-index no longer produces (#23514)."""
        for rid in ids:
            self._records.pop(rid, None)

    def get(self, where=None, include=None, ids=None, limit=None, offset=0) -> dict:
        """Paged ``get`` (#23426): a read without ``ids`` must carry ``limit``; rows are sliced by offset/limit."""
        assert ids is not None or limit is not None, "unbounded collection.get"
        matched = [(i, m) for i, m in self._records.items() if _matches(m, where) and (ids is None or i in ids)]
        if limit is not None:
            matched = matched[offset : offset + limit]
        return {"ids": [i for i, _ in matched], "metadatas": [m for _, m in matched]}


def _matches(meta: dict, where: dict | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        return all(_matches(meta, clause) for clause in where["$and"])
    return all(meta.get(key) == (val["$eq"] if isinstance(val, dict) else val) for key, val in where.items())


def _embedder() -> MagicMock:
    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(side_effect=lambda text: [float(len(text) % 7)] * 4)
    return embed_model


def _indexer(tmp_path: Path, collection, source_id: str = SOURCE) -> CodeIndexer:
    return CodeIndexer(
        collection=collection, embed_model=_embedder(), source_id=source_id, cache_file=tmp_path / ".cache.json"
    )


# ---------------------------------------------------------------------------
# Every record carries its registry source, and node ids are per source (#21010)
# ---------------------------------------------------------------------------


def test_an_indexer_requires_a_well_formed_source() -> None:
    for bad in ("", "*", "a:b", "../x"):
        with pytest.raises(ValueError):
            CodeIndexer(collection=MagicMock(), embed_model=MagicMock(), source_id=bad)


@pytest.mark.asyncio
async def test_nodes_and_edges_carry_the_registry_source_and_edges_name_their_caller(tmp_path) -> None:
    files = {"helpers.py": b"def helper(): pass\n", "user.py": b"def run():\n    helper()\n"}
    await asyncio.to_thread(_write_sources, tmp_path, files)
    collection = _FakeCollection()
    await _indexer(tmp_path, collection).index_directory(str(tmp_path))

    records = [m for m in collection._records.values() if m.get("record_type") in ("node", "edge", "graph_provenance")]
    assert {m["record_type"] for m in records} == {"node", "edge", "graph_provenance"}
    assert all(m["source_id"] == SOURCE for m in records)
    (edge,) = [m for m in records if m["record_type"] == "edge"]
    assert edge["caller_id"] == _n("user.run") and edge["target_id"] == _n("helpers.helper")
    node_ids = [i for i, m in collection._records.items() if m.get("record_type") == "node"]
    assert node_ids and all(i.startswith(f"{SOURCE}:") for i in node_ids)


@pytest.mark.asyncio
async def test_the_same_path_in_two_sources_is_two_nodes_and_never_resolves_across(tmp_path) -> None:
    """Both sources hold ``helpers.py``; only the first holds the caller. Neither graph reaches into the other."""
    collection = _FakeCollection()
    first, second = _indexer(tmp_path, collection), _indexer(tmp_path, collection, OTHER_SOURCE)
    tree_a, tree_b = tmp_path / "a", tmp_path / "b"
    await asyncio.to_thread(
        _write_sources, tree_a, {"helpers.py": b"def helper(): pass\n", "service.py": b"def run():\n    helper()\n"}
    )
    await asyncio.to_thread(
        _write_sources,
        tree_b,
        {"helpers.py": b"def helper(): pass\n", "lonely.py": b"def other():\n    missing_fn()\n"},
    )
    await first.index_directory(str(tree_a))
    await second.index_directory(str(tree_b))

    assert _n("helpers.helper") in collection._records and _n("helpers.helper", OTHER_SOURCE) in collection._records
    mine = await find_callers(collection, target_id=_n("helpers.helper"), source_id=SOURCE)
    theirs = await find_callers(collection, target_id=_n("helpers.helper", OTHER_SOURCE), source_id=OTHER_SOURCE)
    assert [e["caller_id"] for e in mine] == [_n("service.run")] and theirs == []
    # the other source's lookup for this source's target finds nothing either
    assert await find_callers(collection, target_id=_n("helpers.helper"), source_id=OTHER_SOURCE) == []


@pytest.mark.asyncio
async def test_a_source_indexed_before_scoping_is_reindexed_not_skipped(tmp_path) -> None:
    """A hash cache entry written by the unscoped indexer (bare rel path) must not hide the file."""
    import json as _json

    src = tmp_path / "module.py"
    await asyncio.to_thread(src.write_bytes, SIMPLE_PYTHON)
    indexer = _indexer(tmp_path, _FakeCollection())
    legacy = {"module.py": indexer._compute_hash(str(src))}
    await asyncio.to_thread(indexer._cache_file.write_text, _json.dumps(legacy), encoding="utf-8")
    indexer._hash_cache = legacy

    result = await indexer.index_file(str(src), root_dir=str(tmp_path))
    assert result.success > 0 and result.skipped == 0


async def _cancelled_build_events(cancels: int) -> list[str]:
    """Order of write-finished vs claim-release when a build awaiting a threaded write is cancelled *cancels* times."""
    import threading

    from services.knowledge.code_graph_records import call_collection

    started, release, events = threading.Event(), threading.Event(), []

    def slow_write(**_kw) -> None:
        started.set()
        release.wait(5)
        events.append("write-finished")

    async def lease() -> None:
        return None

    async def build() -> None:
        try:
            await call_collection(slow_write, lease=lease)
        finally:
            events.append("claim-released")  # the backfill's finally

    task = asyncio.ensure_future(build())
    await asyncio.to_thread(started.wait, 5)
    for _ in range(cancels):
        task.cancel()
        await asyncio.sleep(0)
    assert not task.done(), "every cancellation must keep waiting for the in-flight write"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("cancels", [1, 2, 3])
async def test_the_claim_is_released_only_after_the_write_however_often_the_build_is_cancelled(cancels) -> None:
    """#22435: a second cancel (keepalive, then shutdown) must not let the claim release overtake the write."""
    assert await _cancelled_build_events(cancels) == ["write-finished", "claim-released"]
