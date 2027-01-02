# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The readers that bypass ``KB.search`` never see a research-quarantined chunk (#19163).

The reindex job and the near-duplicate check apply the canonical ``without_quarantine`` filter; the two
readers proven unable to see a quarantined row are re-checked from source against their written proof.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_vectorization
from autobot_shared.ssot_config import config
from knowledge.facts import FactsMixin
from knowledge.platform_docs import PLATFORM_DOCS_GRANT
from knowledge.quarantine import without_quarantine
from knowledge.serving import SUPERSEDED_WHERE
from knowledge.where_combine import and_where
from tests.fixtures.paged_collection import PagedCollection

_REPO = Path(__file__).resolve().parents[2]
_CLAUSE = {"collection": {"$ne": config.research_quarantine_collection}}


@pytest.mark.asyncio
async def test_unenriched_scan_excludes_quarantined_chunks():
    collection = PagedCollection([], is_async=True)

    await knowledge_vectorization._fetch_unenriched_ids(collection, 10)

    (call,) = collection.calls
    assert call["where"] == without_quarantine({"has_context": {"$ne": True}})
    assert _CLAUSE in call["where"]["$and"]


@pytest.mark.asyncio
@pytest.mark.parametrize("total", [7, 6, 0])
async def test_unenriched_scan_pages_with_the_caller_batch_size(total):
    rows = [(f"c{i}", {"has_context": False}, "") for i in range(total)]
    collection = PagedCollection(rows, is_async=True, filter_where=False)

    ids = await knowledge_vectorization._fetch_unenriched_ids(collection, 3)

    assert ids == [f"c{i}" for i in range(total)]
    assert collection.offsets() == [3 * k for k in range(total // 3 + 1)]
    assert all(c["limit"] == 3 and c["include"] == [] for c in collection.calls)


@pytest.mark.asyncio
async def test_unenriched_scan_failure_mid_scan_raises_as_before():
    collection = PagedCollection(
        [(f"c{i}", {}, "") for i in range(7)], is_async=True, filter_where=False, fail_at_call=2
    )
    with pytest.raises(ConnectionError):
        await knowledge_vectorization._fetch_unenriched_ids(collection, 3)


@pytest.mark.asyncio
async def test_chunk_fetch_by_id_excludes_quarantined_chunks():
    collection = MagicMock()
    collection.get = AsyncMock(return_value={"ids": [], "documents": [], "metadatas": []})

    await knowledge_vectorization._fetch_chunks_by_ids(collection, ["a"])

    assert collection.get.await_args.kwargs["where"] == without_quarantine()


@pytest.mark.asyncio
async def test_near_duplicate_check_excludes_quarantined_facts():
    chroma = MagicMock()
    chroma.query.return_value = {"ids": [[]], "distances": [[]], "metadatas": [[]]}
    kb = FactsMixin.__new__(FactsMixin)
    kb.vector_store = MagicMock(_collection=chroma)

    with patch("knowledge.facts._generate_embedding_with_npu_fallback", AsyncMock(return_value=[0.1])):
        await kb._find_duplicate("text")

    where = chroma.query.call_args.kwargs["where"]
    assert where == and_where(without_quarantine(), SUPERSEDED_WHERE)
    assert _CLAUSE in where["$and"] and SUPERSEDED_WHERE in where["$and"]


def _matches(where: dict, metadata: dict) -> bool:
    """The slice of Chroma's where grammar the duplicate check uses: ``$and`` and ``$ne`` on one key."""
    if "$and" in where:
        assert len(where["$and"]) >= 2  # Chroma refuses a one-clause $and
        return all(_matches(clause, metadata) for clause in where["$and"])
    ((key, cond),) = where.items()
    return metadata.get(key) != cond["$ne"]


@pytest.mark.asyncio
async def test_a_superseded_fact_is_never_a_duplicate_target_and_a_live_one_still_is():
    hits = [{"fact_id": "old", "superseded_pending": True}, {"fact_id": "live"}]

    def query(*, where, **_):
        kept = [m for m in hits if _matches(where, m)]
        return {"ids": [[m["fact_id"] for m in kept]], "distances": [[0.0] * len(kept)], "metadatas": [kept]}

    chroma = MagicMock()
    chroma.query.side_effect = query
    kb = FactsMixin.__new__(FactsMixin)
    kb.vector_store = MagicMock(_collection=chroma)
    with patch("knowledge.facts._generate_embedding_with_npu_fallback", AsyncMock(return_value=[0.1])):
        found = await kb._find_duplicate("text")
        hits.pop()  # only the superseded copy is left: the new identical fact is not a duplicate of it
        assert await kb._find_duplicate("text") is None
    assert found["fact_id"] == "live"


def _tree(rel: str) -> ast.Module:
    return ast.parse((_REPO / rel).read_text(encoding="utf-8"))


def test_doc_indexer_has_one_writer_whose_metadata_has_no_collection_key():
    tree = _tree("autobot-backend/services/knowledge/doc_index_batches.py")
    writes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("upsert", "add", "update")]
    on_collection = [n for n in writes if isinstance(n.value, ast.Name) and n.value.id == "collection"]
    service = _tree("autobot-backend/services/knowledge/doc_indexer.py")
    assert not [
        n
        for n in ast.walk(service)
        if isinstance(n, ast.Attribute)
        and n.attr in ("upsert", "add")
        and isinstance(n.value, ast.Attribute)
        and n.value.attr == "_collection"
    ]
    assert len(on_collection) == 1

    index_chunk = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_piece_for_chunk")
    literal = next(
        n.value
        for n in ast.walk(index_chunk)
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "metadata"
    )
    keys = {k.value for k in literal.keys if isinstance(k, ast.Constant)}
    spreads = [v.id for k, v in zip(literal.keys, literal.values) if k is None and isinstance(v, ast.Name)]
    assert spreads == ["PLATFORM_DOCS_GRANT"] and None not in [k for k in literal.keys if k is not None]
    assert "collection" not in keys and "collection" not in PLATFORM_DOCS_GRANT


def test_rag_benchmarks_reads_only_in_process_ephemeral_collections():
    source = (_REPO / "autobot-backend/knowledge/rag_benchmarks.py").read_text(encoding="utf-8")
    openers = ("get_async_default_client", "get_async_chromadb_client", "PersistentClient", "HttpClient", "chromadb.")
    for opener in openers:
        assert opener not in source, f"it opens a store itself: {opener}"


def test_the_rag_route_hands_the_benchmark_the_collection_of_an_in_process_client_only():
    tree = _tree("autobot-backend/api/knowledge_rag.py")
    by_function = [
        [(ast.unparse(call.func), call.args) for call in ast.walk(function) if isinstance(call, ast.Call)]
        for function in tree.body
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    (calls,) = [calls for calls in by_function if "run_benchmark_suite" in [name for name, _ in calls]]

    # Everything in that function that opens a store or takes a collection, by any client or helper.
    opened = sorted(name for name, _ in calls if "client" in name.rsplit(".", 1)[-1].lower() or "collection" in name)
    assert opened == ["chromadb.EphemeralClient", "client.create_collection", "collection.add"]
    assert [ast.unparse(args[0]) for name, args in calls if name == "run_benchmark_suite"] == ["collection"]


def test_every_proof_names_an_existing_reader():
    from repo_tests.quarantine_bypass_readers_19163 import PROVEN_NO_QUARANTINED_ROWS

    assert all((_REPO / path).is_file() for path in PROVEN_NO_QUARANTINED_ROWS)
