# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An index run with no source never deletes another source's rows (#23166).

The Index button sent ``{root_path}`` with no source selected; the run then had ``source_id=None`` and
``_recreate_chromadb_collection`` dropped the collection every source shares. Contrast: the fake collection
below holds the rows of two sources, and the run that has none of its own must leave them all.
"""

from __future__ import annotations

import ast
import tokenize
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import chromadb_storage
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.endpoints.declarations import _query_chromadb_declarations
from api.source_scope import analysis_scope, is_analysis_scope, require_source_id
from autobot_shared.testfile_names import is_test_filename

_PACKAGE = Path(__file__).parent


class _SharedCollection:
    """The one ``autobot_code`` collection: rows of several sources, ``where={"source_id": x}`` filtering."""

    def __init__(self) -> None:
        self.rows = {"a1": "src-a", "a2": "src-a", "b1": "src-b"}

    async def get(self, where=None, include=None, limit=None, offset=None):
        assert limit is not None and offset is not None, "unbounded read (#23426)"
        wanted = (where or {}).get("source_id")
        ids = [i for i, s in self.rows.items() if wanted is None or s == wanted]
        return {"ids": ids[offset : offset + limit]}

    async def delete(self, ids):
        for i in ids:
            self.rows.pop(i, None)


class _Client:
    """A client whose ``delete_collection`` empties the shared collection, as ChromaDB's does."""

    def __init__(self, collection: _SharedCollection) -> None:
        self.collection = collection
        self.dropped = False

    async def delete_collection(self, name: str) -> None:
        self.dropped = True
        self.collection.rows.clear()

    async def get_or_create_collection(self, name, metadata=None):
        return self.collection


@pytest.fixture
def shared(monkeypatch):
    collection = _SharedCollection()
    client = _Client(collection)
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=client))
    return collection, client


async def test_a_run_with_no_source_leaves_every_sources_rows_intact(shared):
    collection, client = shared
    with pytest.raises(ValueError):
        await chromadb_storage._recreate_chromadb_collection("task", source_id=None)
    assert collection.rows == {"a1": "src-a", "a2": "src-a", "b1": "src-b"}
    assert client.dropped is False


async def test_initialising_a_run_with_no_source_is_refused_before_any_cleanup(monkeypatch):
    clear = AsyncMock()
    monkeypatch.setattr(chromadb_storage, "_clear_redis_codebase_cache", clear)
    update_phase = MagicMock()
    with pytest.raises(ValueError):
        await chromadb_storage._initialize_chromadb_collection("task", AsyncMock(), update_phase, source_id=None)
    clear.assert_not_called()
    update_phase.assert_not_called()


async def test_a_scoped_run_deletes_no_rows(shared):
    collection, client = shared
    await chromadb_storage._recreate_chromadb_collection("task", source_id=analysis_scope("/work/a"))
    assert collection.rows == {"a1": "src-a", "a2": "src-a", "b1": "src-b"}
    assert client.dropped is False


def test_a_root_path_run_is_indexed_under_its_own_analysis_scope() -> None:
    """Dev mode keeps working: the run gets a scope id of its own, which the storage layer accepts."""
    scope = analysis_scope("/work/project")
    assert is_analysis_scope(scope) and require_source_id(scope, "index run") == scope
    assert scope != analysis_scope("/work/other")
    assert "analysis_scope(root_path)" in Path(indexing.__file__).read_text(encoding="utf-8")


def _matches(metadata: dict, where: dict) -> bool:
    """The ``where`` shapes the store queries send: ``$and``, ``$in`` and equality."""
    if "$and" in where:
        return all(_matches(metadata, clause) for clause in where["$and"])
    return all(metadata.get(k) in v["$in"] if isinstance(v, dict) else metadata.get(k) == v for k, v in where.items())


class _Rows:
    """Stored rows, read the way ``get_all_paginated`` reads a collection."""

    def __init__(self) -> None:
        self.metadatas: dict = {}

    def get(self, where=None, include=None, limit=None, offset=None):
        found = [(i, m) for i, m in self.metadatas.items() if _matches(m, where or {})]
        page = found[offset : offset + limit]
        return {"ids": [i for i, _ in page], "metadatas": [m for _, m in page]}


def _analysis_results(function_name: str) -> dict:
    """The smallest analysis result the storage stage accepts: one function."""
    counts = ("total_files", "total_lines", "python_files", "javascript_files", "vue_files")
    stats = dict.fromkeys(counts + ("total_functions", "total_classes"), 1)
    return {
        "all_functions": [{"name": function_name, "file_path": "m.py"}],
        "all_classes": [],
        "files": {},
        "stats": {**stats, "last_indexed": "now"},
    }


async def _store(rows: _Rows, function_name: str, source_id: str) -> None:
    ids, _documents, metadatas = await chromadb_storage._prepare_batch_data(
        _analysis_results(function_name), "task", AsyncMock(), MagicMock(), source_id=source_id
    )
    rows.metadatas.update(zip(ids, metadatas))


async def test_a_root_path_runs_rows_are_read_back_under_its_own_scope_only(monkeypatch):
    """The scope the endpoint starts the run under is the one its rows are stored and queried by.

    Storage and store query only: the HTTP route's source authorization is not exercised here.
    """
    start = AsyncMock(return_value={"task_id": "task", "status": "started"})
    monkeypatch.setattr(indexing, "_validate_and_get_path", AsyncMock(return_value="/work/project"))
    monkeypatch.setattr(indexing, "start_or_queue_index", start)
    await indexing.index_codebase(MagicMock(), indexing.IndexCodebaseRequest(root_path="/work/project"))
    scope = start.await_args.args[0]
    assert scope == analysis_scope("/work/project")

    rows = _Rows()
    await _store(rows, "from_another_source", "src-a")
    await _store(rows, "from_the_root_run", scope)

    def names(source_id: str) -> list:
        return [d["name"] for d in _query_chromadb_declarations(rows, source_id)[0]]

    assert names(scope) == ["from_the_root_run"]
    assert names("src-a") == ["from_another_source"]


def _calls_delete_collection(source: str) -> bool:
    """True when the source calls ``delete_collection`` (bare or as an attribute): comments and strings never count."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr == "delete_collection") or (
            isinstance(func, ast.Name) and func.id == "delete_collection"
        ):
            return True
    return False


def test_the_collection_drop_detector_sees_calls_only() -> None:
    """Control: a comment or a string naming it passes; a real call, awaited or not, trips the detector."""
    assert not _calls_delete_collection("# never client.delete_collection(name)\nx = 1\n")
    assert not _calls_delete_collection('"""delete_collection"""\nNAME = "delete_collection"\n')
    assert _calls_delete_collection("async def f(c):\n    await c.delete_collection('x')\n")
    assert _calls_delete_collection("delete_collection('x')\n")


def test_no_code_in_the_indexing_package_drops_a_collection() -> None:
    """The shared collection is never dropped by an index run (#23166): one module may call `delete_collection`.

    ``collection_retirement.py`` removes a source's own run collections, and the old shared one only after an
    approval (#24434); ``code_generations_24434_test.py`` pins what it refuses.
    """
    files = [p for p in _PACKAGE.rglob("*.py") if not is_test_filename(p.name, include_js=False)]
    assert len(files) >= 20, f"only {len(files)} modules found: the sweep did not look where it should"
    found = []
    for path in files:
        with tokenize.open(path) as handle:
            if _calls_delete_collection(handle.read()):
                found.append(path.name)
    assert found == ["collection_retirement.py"], f"only the retirement module may drop a collection: {sorted(found)}"
