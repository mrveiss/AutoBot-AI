# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for chromadb_storage._delete_source_documents (Issue #6695).

Background: the helper passed AsyncChromaDBCollection.get/.delete (both
``async def``) to ``asyncio.to_thread``, which calls but does not await them.
The result was a coroutine object, not a dict — ``existing.get("ids")`` then
raised AttributeError silently swallowed by the broad except. Source
documents were never deleted; re-indexing accumulated duplicates.

These tests fail against the pre-#6695 code (``existing`` is a coroutine →
``existing.get("ids")`` raises ``AttributeError: 'coroutine' object has no
attribute 'get'`` and the bug branch logs a warning instead of deleting).
"""

import ast
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import chromadb_storage
from api.codebase_analytics.chromadb_storage import (
    _delete_source_documents,
    _prepare_batch_data,
    _prepare_import_document,
    _prepare_imports_batch,
    _prepare_stats_document,
)
from autobot_shared.testfile_names import is_test_filename
from tests.fixtures.paged_collection import PagedCollection
from utils import chroma_paging


def _source_collection(ids, source_id="source-X", **kwargs):
    """Paged-contract collection holding ``ids`` for ``source_id`` (limit/offset asserted on every get; #23426)."""
    rows = [(i, {"source_id": source_id}, "") for i in ids]
    collection = PagedCollection(rows, is_async=True, **kwargs)
    collection.delete = AsyncMock(return_value=None)
    return collection


class TestDeleteSourceDocuments:
    """Issue #6695: async-in-to_thread bug for AsyncChromaDBCollection; #23426: the scan is paged."""

    @pytest.mark.asyncio
    async def test_awaits_get_directly_and_deletes_returned_ids(self):
        """``collection.get`` and ``.delete`` must be awaited (not to_thread'd)."""
        collection = _source_collection(["a", "b", "c"])

        await _delete_source_documents(collection, "task-1", "source-X")

        assert [(c["where"], c["include"]) for c in collection.calls] == [({"source_id": "source-X"}, [])]
        collection.delete.assert_awaited_once_with(ids=["a", "b", "c"])

    @pytest.mark.asyncio
    async def test_no_op_when_no_existing_documents(self):
        """Empty result must not call delete."""
        collection = _source_collection([])

        await _delete_source_documents(collection, "task-2", "source-Y")

        assert len(collection.calls) == 1
        collection.delete.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_batches_delete_for_large_id_sets(self, monkeypatch):
        """The scan pages the whole source first, then ``delete`` runs once per 5000-id batch."""
        monkeypatch.setattr(chromadb_storage, "CHROMADB_BATCH_SIZE", 5000)
        monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", 3000)
        ids = [f"id-{i}" for i in range(12_345)]  # 3 batches: 5000 + 5000 + 2345; 5 scan pages
        collection = _source_collection(ids, source_id="source-Z")

        await _delete_source_documents(collection, "task-3", "source-Z")

        assert collection.offsets() == [0, 3000, 6000, 9000, 12000]
        assert collection.delete.await_count == 3
        called_batches = [c.kwargs["ids"] for c in collection.delete.await_args_list]
        assert [len(b) for b in called_batches] == [5000, 5000, 2345]
        assert [i for b in called_batches for i in b] == ids

    @pytest.mark.asyncio
    async def test_exact_multiple_of_the_page_has_no_duplicate_ids(self, monkeypatch):
        monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", 4)
        ids = [f"id-{i}" for i in range(8)]
        collection = _source_collection(ids)

        await _delete_source_documents(collection, "task-5", "source-X")

        assert collection.offsets() == [0, 4, 8]
        assert [i for c in collection.delete.await_args_list for i in c.kwargs["ids"]] == ids

    @pytest.mark.asyncio
    async def test_other_sources_rows_are_never_deleted(self):
        collection = _source_collection(["a", "b"], source_id="source-OTHER")

        await _delete_source_documents(collection, "task-6", "source-X")

        collection.delete.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failure_raises_and_a_failed_scan_deletes_nothing(self, monkeypatch):
        """#22642: a failed purge must reach the caller, never be swallowed."""
        monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", 4)
        collection = _source_collection([f"id-{i}" for i in range(8)], fail_at_call=2)

        with pytest.raises(Exception):
            await _delete_source_documents(collection, "task-4", "source-X")

        collection.delete.assert_not_awaited()


class TestReindexAfterAFailedDelete:
    """#22642: a run must not write over old documents that could not be deleted."""

    @pytest.mark.asyncio
    async def test_no_collection_is_handed_to_the_run(self, monkeypatch):
        collection = MagicMock()
        collection.get = AsyncMock(side_effect=ConnectionError("index down"))
        client = MagicMock()
        client.get_or_create_collection = AsyncMock(return_value=collection)
        fallback = AsyncMock(return_value=collection)
        monkeypatch.setattr(chromadb_storage, "INCREMENTAL_INDEXING_ENABLED", False)
        monkeypatch.setattr(chromadb_storage, "get_code_collection_async", fallback)
        monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=client))

        assert await chromadb_storage._open_collection("task-7", AsyncMock(), "source-X") is None
        fallback.assert_not_awaited()


class TestPrepareImportDocument:
    """Issue #12364: per-file import lists are persisted to the index so
    import-tree/dependencies can read from ChromaDB instead of re-walking
    the filesystem on every request."""

    def test_metadata_round_trips_import_list(self):
        doc_id, doc_text, metadata = _prepare_import_document(
            "pkg/mod.py", ["os", "pkg.other"], idx=0, source_id="src-A"
        )

        assert metadata["type"] == "import"
        assert metadata["file_path"] == "pkg/mod.py"
        assert json.loads(metadata["imports"]) == ["os", "pkg.other"]
        assert metadata["source_id"] == "src-A"
        assert doc_id == "src-A_import_0_pkg/mod.py"
        assert "pkg/mod.py" in doc_text

    def test_no_source_id_is_refused(self):
        """#17758: was `test_no_source_id_omits_source_metadata_and_prefix`.

        That test asserted the behaviour without recording a reason for it, and
        the behaviour was a defect: a document with no `source_id` metadata is
        invisible to every source-scoped `where` filter, and a doc id with no
        source prefix collides with the same index from another source -- one
        overwrites the other. Two projects storing their import documents would
        lose each other's.

        Checked before changing it: nothing in this file, its class docstring
        (#12364, about .py filtering) or the surrounding tests records unscoped
        storage as intended. The scoped case two tests up is the one asserted as
        correct. So this pins the refusal now, on the same line of code.
        """
        with pytest.raises(ValueError, match="source_id"):
            _prepare_import_document("mod.py", [], idx=3, source_id=None)


class TestPrepareImportsBatch:
    """#12364: only .py files get import documents; count reflects offset."""

    async def test_only_python_files_get_import_documents(self):
        files = {
            "a.py": {"imports": ["os"]},
            "b.js": {"imports": []},
            "sub/c.py": {"imports": ["a"]},
        }
        batch_ids, batch_documents, batch_metadatas = [], [], []

        async def _noop_progress(**kwargs):
            return None

        # source_id is required since #17758; this test is about .py filtering,
        # so it supplies one rather than exercising the refusal.
        total = await _prepare_imports_batch(
            files,
            batch_ids,
            batch_documents,
            batch_metadatas,
            _noop_progress,
            total_items=10,
            items_offset=5,
            source_id="src-A",
        )

        stored_paths = {m["file_path"] for m in batch_metadatas}
        assert stored_paths == {"a.py", "sub/c.py"}
        assert total == 5 + 2

    async def test_prepare_batch_data_includes_import_documents(self):
        """End-to-end: _prepare_batch_data (the real call site) emits import
        docs alongside functions/classes/stats."""
        analysis_results = {
            "all_functions": [],
            "all_classes": [],
            "files": {"mod.py": {"imports": ["os", "sys"]}},
            "stats": {
                "total_files": 1,
                "total_lines": 10,
                "python_files": 1,
                "javascript_files": 0,
                "vue_files": 0,
                "total_functions": 0,
                "total_classes": 0,
                "last_indexed": "now",
                "lines_by_category": {},
            },
        }

        async def _noop_progress(**kwargs):
            return None

        def _noop_phase(*args, **kwargs):
            return None

        batch_ids, batch_documents, batch_metadatas = await _prepare_batch_data(
            analysis_results, "task-import", _noop_progress, _noop_phase, source_id="src-A"
        )

        import_metas = [m for m in batch_metadatas if m["type"] == "import"]
        assert len(import_metas) == 1
        assert import_metas[0]["file_path"] == "mod.py"
        assert json.loads(import_metas[0]["imports"]) == ["os", "sys"]
        assert batch_ids and batch_documents


_STATS_RESULTS = {
    "stats": {
        "total_files": 1,
        "total_lines": 2,
        "python_files": 1,
        "javascript_files": 0,
        "vue_files": 0,
        "total_functions": 0,
        "total_classes": 0,
        "last_indexed": "2026-01-01",
        "lines_by_category": {"code": 2},
    }
}


class TestPrepareStatsDocument:
    """#17665: the stats preparer shares the other preparers' refusal boundary."""

    def test_scoped_carries_source_id_and_per_source_id(self):
        stats_id, _doc, metadata = _prepare_stats_document(_STATS_RESULTS, source_id="src-A")

        assert metadata["source_id"] == "src-A"
        assert metadata["type"] == "stats"
        assert stats_id == "codebase_stats_src-A"

    @pytest.mark.parametrize("missing", [None, ""])
    def test_unscoped_is_refused(self, missing):
        with pytest.raises(ValueError, match="source_id"):
            _prepare_stats_document(_STATS_RESULTS, source_id=missing)


_PACKAGE = Path(__file__).parent


def _unrouted_preparers(source: str) -> list[str]:
    """Names of `_prepare_*_document` functions that never call `require_source_id`."""
    unrouted = []
    for node in ast.walk(ast.parse(source)):
        is_fn = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        if not (is_fn and node.name.startswith("_prepare_") and node.name.endswith("_document")):
            continue
        calls = {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
        if "require_source_id" not in calls:
            unrouted.append(node.name)
    return unrouted


class TestEveryPreparerRoutesSourceIdThroughRequireSourceId:
    """#17665: the preparer set is derived (AST), not named, so a sixth one cannot slip by."""

    def test_derived_preparers_all_call_require_source_id(self):
        found, unrouted = [], []
        for path in sorted(_PACKAGE.glob("*.py")):
            if is_test_filename(path.name):
                continue
            source = path.read_text(encoding="utf-8")
            found += [
                n.name
                for n in ast.walk(ast.parse(source))
                if isinstance(n, ast.FunctionDef) and n.name.startswith("_prepare_") and n.name.endswith("_document")
            ]
            unrouted += [f"{path.name}:{n}" for n in _unrouted_preparers(source)]

        assert len(found) >= 5, f"discovery found only {found}; re-derive, do not pass vacuously"
        assert not unrouted, f"preparers that do not call require_source_id: {unrouted}"

    def test_contrast_a_preparer_without_it_is_detected(self):
        bad = "def _prepare_x_document(d, source_id=None):\n    m = {}\n    if source_id:\n        m['source_id'] = source_id\n"
        good = "def _prepare_y_document(d, source_id=None):\n    return require_source_id(source_id, 'y')\n"

        assert _unrouted_preparers(bad) == ["_prepare_x_document"]
        assert _unrouted_preparers(good) == []
