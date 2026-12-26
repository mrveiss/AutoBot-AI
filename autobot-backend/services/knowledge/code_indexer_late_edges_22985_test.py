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

from services.knowledge import code_graph_late_edges as late_edges  # noqa: E402
from services.knowledge.code_graph_records import WriteFenced, find_callers  # noqa: E402
from services.knowledge.code_indexer import CodeIndexer  # noqa: E402

SOURCE = "src-a"
HELPER_ID = f"{SOURCE}:z_helpers.helper"


class _Collection:
    """In-memory collection: upsert, update (existing ids only, as ChromaDB does) and get(where=)."""

    def __init__(self) -> None:
        self.records: dict[str, dict] = {}
        self.update_calls: list[dict] = []
        self.update_error: Exception | None = None

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        self.records.update(zip(ids, metadatas))

    def update(self, ids, metadatas, documents=None) -> None:
        self.update_calls.append({"ids": list(ids), "documents": documents})
        if self.update_error is not None:
            raise self.update_error
        self.records.update({i: m for i, m in zip(ids, metadatas) if i in self.records})

    def delete(self, ids) -> None:
        """ChromaDB's delete by id: the prune of records a re-index no longer produces (#23514)."""
        for rid in ids:
            self.records.pop(rid, None)

    def get(self, where=None, include=None, ids=None, limit=None, offset=0) -> dict:
        assert ids is not None or limit is not None, "unbounded collection.get (#23426)"
        wanted = (where or {}).get("$and", [where] if where else [])
        hits = [
            (i, m)
            for i, m in self.records.items()
            if all(m.get(k) == (v["$eq"] if isinstance(v, dict) else v) for clause in wanted for k, v in clause.items())
            and (ids is None or i in ids)
        ]
        if limit is not None:
            hits = hits[offset : offset + limit]
        return {"ids": [i for i, _ in hits], "metadatas": [m for _, m in hits]}

    def edge_to(self, target_name: str) -> dict:
        """The persisted edge record whose call names *target_name*."""
        return next(m for m in self.records.values() if m.get("target_name") == target_name)


def _write(root: Path, files: dict[str, bytes]) -> None:
    for relative, content in files.items():
        (root / relative).write_bytes(content)


def _indexer(collection: _Collection, tmp_path: Path, unembeddable: str | None = None) -> CodeIndexer:
    """An indexer whose embedding model raises for any text containing *unembeddable* (that node's upsert fails)."""

    def embed(text: str) -> list[float]:
        if unembeddable and unembeddable in text:
            raise RuntimeError("embedding failed")
        return [float(len(text) % 7)] * 4

    embed_model = MagicMock()
    embed_model.get_text_embedding = MagicMock(side_effect=embed)
    return CodeIndexer(
        collection=collection, embed_model=embed_model, source_id=SOURCE, cache_file=tmp_path / ".cache.json"
    )


FORWARD_CALL = {
    "a_caller.py": b"def run() -> None:\n    helper()\n",
    "z_helpers.py": b"def helper() -> None:\n    pass\n",
}


async def _index(tmp_path: Path, files: dict[str, bytes], collection: _Collection):
    await asyncio.to_thread(_write, tmp_path, files)
    return await _indexer(collection, tmp_path).index_directory(str(tmp_path))


@pytest.mark.asyncio
async def test_a_caller_that_sorts_before_its_target_is_resolved_on_the_first_index(tmp_path) -> None:
    """a_caller.py is visited before z_helpers.py: its call used to be written unresolved and stay so."""
    collection = _Collection()

    result = await _index(tmp_path, FORWARD_CALL, collection)

    callers = await find_callers(collection, target_id=HELPER_ID, source_id=SOURCE)
    assert [edge["caller_id"] for edge in callers] == [f"{SOURCE}:a_caller.run"]
    assert (result.resolved_edges, result.unresolved_edges) == (1, 0)
    assert len(collection.update_calls) == 1


@pytest.mark.asyncio
async def test_the_late_pass_rewrites_metadata_only_so_nothing_is_re_embedded(tmp_path) -> None:
    """ChromaDB recomputes an embedding from the documents passed to update(); the late pass passes none."""
    collection = _Collection()

    await _index(tmp_path, FORWARD_CALL, collection)

    assert [call["documents"] for call in collection.update_calls] == [None]


@pytest.mark.asyncio
async def test_a_call_that_stays_unresolved_is_not_rewritten_and_stays_unresolved(tmp_path) -> None:
    """Control: nothing the run defines answers the call, so its record stays resolved:False and is not updated."""
    collection = _Collection()

    result = await _index(tmp_path, {"a_caller.py": b"def run() -> None:\n    nowhere()\n"}, collection)

    assert collection.edge_to("nowhere")["resolved"] is False
    assert (result.resolved_edges, result.unresolved_edges) == (0, 1)
    assert collection.update_calls == []


@pytest.mark.asyncio
async def test_only_the_edges_whose_resolution_changed_are_rewritten(tmp_path) -> None:
    """A file that calls a library function and a later-defined one rewrites the second edge alone (F1)."""
    collection = _Collection()
    caller = b"def run() -> None:\n    nowhere()\n    helper()\n"

    result = await _index(tmp_path, {**FORWARD_CALL, "a_caller.py": caller}, collection)

    assert [len(call["ids"]) for call in collection.update_calls] == [1]
    assert collection.update_calls[0]["ids"][0].endswith("::helper")
    assert collection.edge_to("nowhere")["resolved"] is False
    assert (result.resolved_edges, result.unresolved_edges) == (1, 1)


@pytest.mark.asyncio
async def test_a_failed_update_is_logged_and_the_edges_stay_as_first_written(tmp_path, monkeypatch) -> None:
    """A write error in the late pass must not fail the run; the call stays unresolved and the counters say so."""
    collection = _Collection()
    collection.update_error = RuntimeError("chroma down")
    log = MagicMock()
    monkeypatch.setattr(late_edges, "logger", log)

    result = await _index(tmp_path, FORWARD_CALL, collection)

    log.warning.assert_called_once()
    assert "late call resolution failed" in log.warning.call_args.args[0]
    assert collection.edge_to("helper")["resolved"] is False
    assert (result.resolved_edges, result.unresolved_edges) == (0, 1)


@pytest.mark.asyncio
async def test_a_lost_lease_during_the_late_pass_is_raised_not_swallowed(tmp_path) -> None:
    """WriteFenced means the build no longer owns the source: the run must stop, not log and carry on."""
    collection = _Collection()
    collection.update_error = WriteFenced("claim lost")
    indexer = _indexer(collection, tmp_path)
    await asyncio.to_thread(_write, tmp_path, FORWARD_CALL)

    with pytest.raises(WriteFenced):
        await indexer.index_directory(str(tmp_path))

    assert indexer._late_edges is None
    assert indexer._hash_cache.get(indexer._cache_key("a_caller.py")) is None, "the interrupted caller stays cached"


@pytest.mark.asyncio
async def test_a_caller_whose_edges_were_never_written_is_not_counted_as_resolved(tmp_path) -> None:
    """The caller's node upsert fails, so it has no edge record; updating its id would be silently dropped."""
    collection = _Collection()
    await asyncio.to_thread(_write, tmp_path, FORWARD_CALL)

    result = await _indexer(collection, tmp_path, unembeddable="FUNCTION run").index_directory(str(tmp_path))

    assert not [m for m in collection.records.values() if m.get("record_type") == "edge"]
    assert collection.update_calls == []
    assert (result.resolved_edges, result.unresolved_edges) == (0, 1)


@pytest.mark.asyncio
async def test_a_file_whose_late_update_failed_is_forgotten_so_the_next_run_retries_it(tmp_path, monkeypatch) -> None:
    """The caller's cached hash would hide it forever: the failed late pass drops it and the run does not fail."""
    collection = _Collection()
    collection.update_error = RuntimeError("chroma down")
    await asyncio.to_thread(_write, tmp_path, FORWARD_CALL)
    indexer = _indexer(collection, tmp_path)

    await indexer.index_directory(str(tmp_path))

    assert indexer._hash_cache.get(indexer._cache_key("a_caller.py")) is None
    assert indexer._hash_cache.get(indexer._cache_key("z_helpers.py")) is not None
    collection.update_error = None
    result = await _indexer(collection, tmp_path).index_directory(str(tmp_path))
    assert collection.edge_to("helper")["resolved"] is True
    assert (result.resolved_edges, result.unresolved_edges) == (1, 0)


@pytest.mark.asyncio
async def test_re_resolve_reports_the_files_whose_update_failed(monkeypatch) -> None:
    """The helper returns the failed rel_paths, and only those."""
    from types import SimpleNamespace

    from autobot_shared.code_graph import resolve_call

    edge = {"kind": "calls", "target_name": "helper", "module_path": "m", "current_class": None}
    first = resolve_call("helper", "m", None, set())
    pending = {"bad.py": [("c1", edge, first)], "good.py": [("c2", edge, first)]}

    async def write(ids, metadatas):
        if "c1" in ids[0]:
            raise RuntimeError("down")

    aggregate = SimpleNamespace(resolved_edges=0, unresolved_edges=2)
    failed = await late_edges.re_resolve_late_edges(pending, {"m.helper"}, SOURCE, write, aggregate)

    assert failed == ["bad.py"]


@pytest.mark.asyncio
async def test_a_refreshed_caller_queues_its_unresolved_calls_for_the_late_pass(tmp_path) -> None:
    """The refresh path writes the edges with their first resolution; a full index would also queue them (#22985)."""
    from services.knowledge.code_indexer import CodeIndexResult

    collection = _Collection()
    await _index(tmp_path, FORWARD_CALL, collection)
    indexer = _indexer(collection, tmp_path)
    indexer._known_ids = {f"{SOURCE}:a_caller.run"}  # the target's file is not visited yet
    indexer._late_edges = {}
    result = CodeIndexResult()
    extracted = await indexer._extract_file(str(tmp_path / "a_caller.py"), "a_caller.py", ".py", True, result)

    assert await indexer._refresh_line_ranges("a_caller.py", extracted, result)

    assert [(caller, edge["target_name"]) for caller, edge, _ in indexer._late_edges["a_caller.py"]] == [
        (f"{SOURCE}:a_caller.run", "helper")
    ]
    assert (result.edges, result.resolved_edges, result.unresolved_edges) == (1, 0, 1)


@pytest.mark.asyncio
async def test_a_target_whose_store_failed_leaves_its_forward_caller_unresolved(tmp_path) -> None:
    """The target's node upsert fails, so no node exists: the call must not be marked resolved or counted."""
    collection = _Collection()
    await asyncio.to_thread(_write, tmp_path, FORWARD_CALL)

    result = await _indexer(collection, tmp_path, unembeddable="FUNCTION helper").index_directory(str(tmp_path))

    assert HELPER_ID not in collection.records
    assert collection.edge_to("helper")["resolved"] is False
    assert collection.update_calls == []
    assert (result.resolved_edges, result.unresolved_edges) == (0, 1)


@pytest.mark.asyncio
async def test_a_caller_blocked_by_a_failed_target_is_retried_once_the_target_stores(tmp_path) -> None:
    """The unchanged caller must not be hash-skipped after its target recovers, or find_callers omits it for good."""
    collection = _Collection()
    await asyncio.to_thread(_write, tmp_path, FORWARD_CALL)
    failing = _indexer(collection, tmp_path, unembeddable="FUNCTION helper")

    await failing.index_directory(str(tmp_path))

    assert failing._hash_cache.get(failing._cache_key("a_caller.py")) is None
    result = await _indexer(collection, tmp_path).index_directory(str(tmp_path))
    callers = await find_callers(collection, target_id=HELPER_ID, source_id=SOURCE)
    assert [edge["caller_id"] for edge in callers] == [f"{SOURCE}:a_caller.run"]
    assert (result.resolved_edges, result.unresolved_edges) == (1, 0)


def test_only_files_whose_calls_a_failed_node_would_resolve_are_blocked() -> None:
    def call(target_name: str) -> tuple:
        return ("caller", {"target_name": target_name, "module_path": "a_caller", "current_class": None}, None)

    pending = {"a_caller.py": [call("helper")], "b_other.py": [call("missing")]}

    assert late_edges.blocked_by_failed_targets(pending, set(), {HELPER_ID}) == ["a_caller.py"]
    assert late_edges.blocked_by_failed_targets(pending, set(), set()) == []
