# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code graph prunes the records it no longer produces, and a re-index of an unchanged source embeds nothing."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.knowledge import code_graph_prune, code_indexer
from services.knowledge.code_graph_provenance import provenance_id
from services.knowledge.code_graph_prune import GraphPruner, delete_source_graph, refresh_stored_provenance
from services.knowledge.code_graph_records import WriteFenced, call_collection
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
    return all(_field_matches(meta.get(key), val) for key, val in where.items())


def _field_matches(value: object, wanted: object) -> bool:
    if isinstance(wanted, dict):
        return value in wanted["$in"] if "$in" in wanted else value == wanted["$eq"]
    return value == wanted


class _Store:
    """In-memory collection with ChromaDB's upsert, update, get(ids/where) and delete semantics."""

    def __init__(self) -> None:
        self.records: dict[str, tuple[str | None, dict]] = {}
        self.refuse_upsert: set[str] = set()
        self.vectors: dict[str, list[float]] = {}
        self.implicit_embeds = 0  # updates ChromaDB would have embedded itself: documents and no embeddings

    def count(self) -> int:
        return len(self.records)

    def upsert(self, ids, embeddings, documents, metadatas) -> None:
        for rid, vector, doc, meta in zip(ids, embeddings, documents, metadatas):
            if rid in self.refuse_upsert:
                raise RuntimeError(f"upsert of {rid} refused")
            self.records[rid], self.vectors[rid] = (doc, meta), vector

    def update(self, ids, metadatas, documents=None, embeddings=None) -> None:
        self.implicit_embeds += documents is not None and embeddings is None
        for index, (rid, meta) in enumerate(zip(ids, metadatas)):
            if rid in self.records:
                self.records[rid] = (documents[index] if documents else self.records[rid][0], meta)

    def delete(self, ids) -> None:
        for rid in ids:
            self.records.pop(rid, None)

    def get(self, ids=None, where=None, include=None, limit=None, offset=0) -> dict:
        """Paged ``get`` (#23426): a read without ``ids`` must carry ``limit``; rows are sliced by offset/limit."""
        assert ids is not None or limit is not None, "unbounded collection.get (#23426)"
        hits = [(rid, v) for rid, v in self.records.items() if (ids is None or rid in ids) and _matches(v[1], where)]
        if limit is not None:
            hits = hits[offset : offset + limit]
        found = {
            "ids": [r for r, _ in hits],
            "documents": [v[0] for _, v in hits],
            "metadatas": [v[1] for _, v in hits],
        }
        if "embeddings" in (include or []):
            found["embeddings"] = [self.vectors[rid] for rid, _ in hits]
        return found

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


def _pruner(store: _Store, write=None) -> GraphPruner:
    async def read(**kwargs):
        return await call_collection(store.get, **kwargs)

    async def direct_write(method, **kwargs):
        await call_collection(method, **kwargs)

    return GraphPruner(read, write or direct_write, store, SOURCE)


def _stale_node(store: _Store, rid: str = f"{SOURCE}:a.old") -> None:
    store.records[rid] = (None, {"record_type": "node", "source_id": SOURCE, "source_path": "a.py"})


async def test_a_failed_prune_is_reported_and_the_file_is_retried(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def old_name():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))

    def refuse(ids) -> None:
        raise RuntimeError("store down")

    store.delete = refuse
    await asyncio.to_thread(_write, root, {"a.py": "def new_name():\n    pass\n"})
    result = await indexer.index_file(str(root / "a.py"), str(root))

    assert any("stale graph records not pruned: store down" in error for error in result.errors)
    assert indexer._cache_key("a.py") not in indexer._hash_cache, "the file must be retried next run"


async def test_a_source_with_no_files_on_the_walk_keeps_every_record(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    before = dict(store.records)

    await asyncio.to_thread((root / "a.py").unlink)
    await indexer.index_directory(str(root))

    assert set(store.records) == set(before)


async def test_a_lost_write_claim_stops_the_prune_instead_of_being_reported(tmp_path) -> None:
    store = _Store()
    _stale_node(store)

    async def fenced(method, **kwargs):
        raise WriteFenced()

    result = SimpleNamespace(errors=[])
    with pytest.raises(WriteFenced):
        await _pruner(store, fenced).prune_file("a.py", {"nodes": [], "edges": []}, result)
    assert result.errors == []
    assert f"{SOURCE}:a.old" in store.records


async def test_a_skipped_or_unextractable_file_keeps_its_records(tmp_path, monkeypatch) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n", "b.py": "def other():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    before = set(store.records)

    await indexer.index_directory(str(root))  # every file is hash-skipped
    assert set(store.records) == before

    def no_grammar(rel_path, content, source_id):
        return {"dep_error": "grammar missing", "nodes": [], "edges": []}

    monkeypatch.setitem(code_indexer._EXTRACTORS, ".py", no_grammar)
    await asyncio.to_thread(_write, root, {"a.py": "def keep():\n    return 1\n"})
    result = await indexer.index_directory(str(root))
    assert result.failed == 1
    assert set(store.records) == before


async def test_a_node_whose_write_failed_keeps_the_records_the_file_still_produces(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def f():\n    pass\n\n\ndef g():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    store.refuse_upsert.add(f"{SOURCE}:a.f")
    # h comes first, so f's line moves and f is rewritten: an identical record would not be written at all (#23514)
    await asyncio.to_thread(
        _write, root, {"a.py": "def h():\n    pass\n\n\ndef f():\n    pass\n\n\ndef g():\n    pass\n"}
    )

    result = await indexer.index_file(str(root / "a.py"), str(root))

    assert result.failed == 1
    assert f"{SOURCE}:a.f" in store.records, "f is still produced: its failed rewrite must not cost the old record"
    assert f"{SOURCE}:a.g" in store.records


async def test_stored_provenance_is_reused_unless_its_document_or_metadata_changed() -> None:
    store = _Store()
    store.records["pid"] = ("doc", {"nodes": 1, "indexed_at": "t1"})
    updates: list[dict] = []

    async def read(**kwargs):
        return store.get(**kwargs)

    async def write(method, **kwargs):
        updates.append(kwargs)

    assert await refresh_stored_provenance(read, write, None, "missing", "doc", {}) is False
    assert await refresh_stored_provenance(read, write, None, "pid", "other doc", {"nodes": 1}) is False
    assert await refresh_stored_provenance(read, write, None, "pid", "doc", {"nodes": 1, "indexed_at": "t2"}) is True
    assert updates == [], "only indexed_at differs: nothing is written"
    assert await refresh_stored_provenance(read, write, None, "pid", "doc", {"nodes": 2, "indexed_at": "t2"}) is True
    assert updates == [{"ids": ["pid"], "metadatas": [{"nodes": 2, "indexed_at": "t2"}]}]


async def test_deleting_a_source_graph_deletes_in_batches(monkeypatch) -> None:
    store = _Store()
    for i in range(5):
        store.records[f"{SOURCE}:n{i}"] = (None, {"record_type": "node", "source_id": SOURCE})
    store.records[f"{OTHER}:n"] = (None, {"record_type": "node", "source_id": OTHER})
    monkeypatch.setattr(code_graph_prune, "DELETE_BATCH_SIZE", 2)
    sizes: list[int] = []
    real_delete = store.delete
    store.delete = lambda ids: (sizes.append(len(ids)), real_delete(ids))
    fenced_calls: list[int] = []

    async def fenced(call):
        fenced_calls.append(1)
        return await call()

    assert await delete_source_graph(store, SOURCE, write=fenced) == 5

    assert sizes == [2, 2, 1]
    assert len(fenced_calls) == 3, "every delete batch goes through the write fence"
    assert set(store.records) == {f"{OTHER}:n"}


async def test_a_file_missing_from_the_walk_but_present_on_disk_is_not_pruned(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n", "b.py": "def gone():\n    pass\n"})
    await _indexer(store, tmp_path).index_directory(str(root))
    store.records[f"{SOURCE}:orphan"] = (None, {"record_type": "node", "source_id": SOURCE})
    before = set(store.records)
    pruner, result = _pruner(store), SimpleNamespace(errors=[])

    await pruner.prune_missing_files(str(root), {"a.py"}, result)  # a walk that skipped an unreadable b.py
    assert set(store.records) == before

    await asyncio.to_thread((root / "b.py").unlink)
    await pruner.prune_missing_files(str(root), {"a.py"}, result)
    assert f"{SOURCE}:b.gone" not in store.records
    assert {f"{SOURCE}:a.keep", f"{SOURCE}:orphan", provenance_id(SOURCE)} <= set(store.records)
    assert result.errors == []


async def test_a_failed_write_of_the_replacement_keeps_the_renamed_functions_old_record(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def old_name():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    store.refuse_upsert.add(f"{SOURCE}:a.new_name")
    await asyncio.to_thread(_write, root, {"a.py": "def new_name():\n    pass\n"})

    result = await indexer.index_file(str(root / "a.py"), str(root))

    assert result.failed == 1
    assert f"{SOURCE}:a.old_name" in store.records, "a failed rename must not leave the file with neither record"


async def test_a_deleted_file_restored_with_identical_bytes_is_indexed_again(tmp_path) -> None:
    store = _Store()
    body = "def keep():\n    pass\n"
    root = await _tree(tmp_path, {"a.py": body, "b.py": "def other():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))

    await asyncio.to_thread((root / "a.py").unlink)
    await indexer.index_directory(str(root))
    assert f"{SOURCE}:a.keep" not in store.records

    await asyncio.to_thread(_write, root, {"a.py": body})
    await indexer.index_directory(str(root))

    assert f"{SOURCE}:a.keep" in store.records, "the stale hash must not skip the restored file"


async def test_a_partly_failed_delete_still_reindexes_the_restored_file(tmp_path, monkeypatch) -> None:
    store = _Store()
    body = "def one():\n    pass\n\n\ndef two():\n    pass\n"
    root = await _tree(tmp_path, {"a.py": body, "b.py": "def other():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    monkeypatch.setattr(code_graph_prune, "DELETE_BATCH_SIZE", 1)
    real_delete, calls = store.delete, []

    def second_batch_fails(ids) -> None:
        calls.append(ids)
        if len(calls) > 1:
            raise RuntimeError("store down")
        real_delete(ids)

    store.delete = second_batch_fails
    await asyncio.to_thread((root / "a.py").unlink)
    await indexer.index_directory(str(root))
    store.delete = real_delete
    await asyncio.to_thread(_write, root, {"a.py": body})
    await indexer.index_directory(str(root))

    assert {f"{SOURCE}:a.one", f"{SOURCE}:a.two"} <= set(store.records)


@pytest.mark.parametrize("change", ["delete", "rename"])
async def test_a_call_into_a_pruned_function_is_left_unresolved(tmp_path, change) -> None:
    store = _Store()
    files = {"a.py": "def run():\n    helper()\n", "b.py": "def helper():\n    pass\n"}
    root = await _tree(tmp_path, files)
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    edge = f"edge::{SOURCE}:a.run::helper"
    assert store.records[edge][1]["target_id"] == f"{SOURCE}:b.helper"

    if change == "delete":
        await asyncio.to_thread((root / "b.py").unlink)
        await _tree(tmp_path, {"c.py": "def unrelated():\n    pass\n"})
    else:
        await asyncio.to_thread(_write, root, {"b.py": "def renamed():\n    pass\n"})
    await indexer.index_directory(str(root))

    assert store.records[edge][1]["target_id"] == ""
    assert store.records[edge][1]["resolved"] is False
    assert indexer._cache_key("a.py") not in indexer._hash_cache, "the caller is resolved again next run"
    embeds = indexer._embed_model.get_text_embedding.call_count

    await indexer.index_directory(str(root))

    assert indexer._embed_model.get_text_embedding.call_count == embeds
    assert store.implicit_embeds == 0
    assert indexer._cache_key("a.py") in indexer._hash_cache


async def test_a_shape_preserving_refresh_also_prunes_older_stale_records(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    _stale_node(store)  # left behind before pruning existed
    embeds = indexer._embed_model.get_text_embedding.call_count
    await asyncio.to_thread(_write, root, {"a.py": "\ndef keep():\n    pass\n"})

    await indexer.index_file(str(root / "a.py"), str(root))

    assert indexer._embed_model.get_text_embedding.call_count == embeds, "the refresh path was taken"
    assert store.implicit_embeds == 0, "the moved node's document goes with its stored embedding"
    assert f"{SOURCE}:a.old" not in store.records


async def test_a_partly_failed_file_prune_leaves_no_removed_id_to_resolve_against(tmp_path, monkeypatch) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"b.py": "def one():\n    pass\n\n\ndef two():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    monkeypatch.setattr(code_graph_prune, "DELETE_BATCH_SIZE", 1)
    real_delete, calls = store.delete, []

    def second_batch_fails(ids) -> None:
        calls.append(ids)
        if len(calls) > 1:
            raise RuntimeError("store down")
        real_delete(ids)

    store.delete = second_batch_fails
    await asyncio.to_thread(_write, root, {"b.py": "def three():\n    pass\n"})
    result = await indexer.index_file(str(root / "b.py"), str(root))

    assert result.errors
    assert not {f"{SOURCE}:b.one", f"{SOURCE}:b.two"} & indexer._known_ids


async def test_callers_of_a_pruned_function_are_rewritten_in_batches(monkeypatch) -> None:
    store = _Store()
    _stale_node(store)
    for name in ("x", "y", "z"):
        meta = {"record_type": "edge", "source_id": SOURCE, "source_path": "c.py", "target_id": f"{SOURCE}:a.old"}
        meta["caller_id"] = f"{SOURCE}:c.{name}"
        store.records[f"edge::{name}"] = (None, meta)
    monkeypatch.setattr(code_graph_prune, "DELETE_BATCH_SIZE", 2)
    sizes: list[int] = []
    real_update = store.update
    store.update = lambda ids, metadatas: (sizes.append(len(ids)), real_update(ids, metadatas))

    await _pruner(store).prune_file("a.py", {"nodes": [], "edges": []}, SimpleNamespace(errors=[]))

    assert sizes == [2, 1]
    assert [store.records[f"edge::{n}"][1]["target_id"] for n in ("x", "y", "z")] == ["", "", ""]


async def test_a_same_file_caller_of_a_moved_function_finds_it_on_the_next_run(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def run():\n    helper()\n\n\ndef helper():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    edge = f"edge::{SOURCE}:a.run::helper"

    await asyncio.to_thread(_write, root, {"a.py": "def run():\n    helper()\n", "z.py": "def helper():\n    pass\n"})
    await indexer.index_directory(str(root))
    embeds = indexer._embed_model.get_text_embedding.call_count
    await indexer.index_directory(str(root))

    assert indexer._embed_model.get_text_embedding.call_count == embeds, "relinking an unchanged file embeds nothing"
    assert store.implicit_embeds == 0
    assert store.records[edge][1]["target_id"] == f"{SOURCE}:z.helper"
    assert store.records[edge][1]["resolved"] is True


async def test_a_deleted_files_ids_do_not_resolve_a_later_single_file_index(tmp_path) -> None:
    store = _Store()
    root = await _tree(tmp_path, {"a.py": "def keep():\n    pass\n", "b.py": "def helper():\n    pass\n"})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    await asyncio.to_thread((root / "b.py").unlink)
    await indexer.index_directory(str(root))

    await asyncio.to_thread(_write, root, {"a.py": "def keep():\n    helper()\n"})
    await indexer.index_file(str(root / "a.py"), str(root))

    assert store.records[f"edge::{SOURCE}:a.keep::helper"][1]["target_id"] == ""


async def test_an_ambiguous_call_resolves_once_only_one_candidate_is_left(tmp_path) -> None:
    store = _Store()
    body = "def helper():\n    pass\n"
    root = await _tree(tmp_path, {"a.py": "def run():\n    helper()\n", "b.py": body, "c.py": body})
    indexer = _indexer(store, tmp_path)
    await indexer.index_directory(str(root))
    edge = f"edge::{SOURCE}:a.run::helper"
    assert store.records[edge][1]["origin"] == "ambiguous"

    await asyncio.to_thread((root / "c.py").unlink)
    await indexer.index_directory(str(root))
    embeds = indexer._embed_model.get_text_embedding.call_count
    await indexer.index_directory(str(root))

    assert indexer._embed_model.get_text_embedding.call_count == embeds, "relinking an unchanged file embeds nothing"
    assert store.implicit_embeds == 0
    assert store.records[edge][1]["target_id"] == f"{SOURCE}:b.helper"


async def test_a_legacy_edge_whose_caller_id_matches_the_source_is_never_deleted() -> None:
    store = _Store()
    legacy = {"record_type": "edge", "source_id": SOURCE, "source_path": "a.py"}  # source_id = caller node id
    store.records["legacy-edge"] = (None, legacy)
    _stale_node(store)

    await _pruner(store).prune_file("a.py", {"nodes": [], "edges": []}, SimpleNamespace(errors=[]))
    await delete_source_graph(store, SOURCE)

    assert set(store.records) == {"legacy-edge"}


@pytest.mark.asyncio
async def test_finding_deleted_files_never_holds_every_record_of_the_source(tmp_path, monkeypatch) -> None:
    store = _Store()
    for i in range(20):
        rel = "gone.py" if i < 2 else "live.py"
        store.records[f"n{i}"] = (None, {"source_id": SOURCE, "record_type": "node", "source_path": rel})
    _write(tmp_path, {"live.py": "x = 1\n"})
    pages, gathered = [], []
    real_gather = code_graph_prune.gather_pages

    async def gather(read, **kwargs):
        found = await real_gather(read, **kwargs)
        gathered.append(len(found["ids"]))
        return found

    def get(**kwargs):
        found = store.get(**kwargs)
        pages.append(len(found["ids"]))
        return found

    monkeypatch.setattr(code_graph_prune, "gather_pages", gather)
    monkeypatch.setattr(code_graph_prune, "METADATA_PAGE_SIZE", 3)
    pruner = _pruner(SimpleNamespace(get=get, update=store.update, delete=store.delete))

    await pruner.prune_missing_files(str(tmp_path), {"live.py"}, SimpleNamespace(errors=[]))

    assert store.ids_of(SOURCE) == {f"n{i}" for i in range(2, 20)}
    assert gathered[0] == 2 and max(gathered) == 2  # only the missing file's records are ever held together
    assert max(pages) <= 3  # the scan for the paths is paged
