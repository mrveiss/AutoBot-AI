# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: the code indexer's whole-source reads are paged; counts match a graph bigger than one page."""

import pytest

from services.knowledge import code_indexer
from services.knowledge.code_indexer import CodeIndexer


class _PagedCollection:
    """Honours ``limit``/``offset`` and ``where`` loosely: rows carry the record type they answer to."""

    def __init__(self, rows, fail_at_call=None):
        self.rows = rows  # list of (id, metadata)
        self.calls = []
        self.fail_at_call = fail_at_call

    def get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded read"
        if self.fail_at_call is not None and len(self.calls) == self.fail_at_call:
            raise ConnectionError("Server disconnected")
        wanted = _wanted(kwargs["where"])
        rows = [(i, m) for i, m in self.rows if all(m.get(k) == v for k, v in wanted.items())]
        rows = rows[kwargs["offset"] : kwargs["offset"] + kwargs["limit"]]
        return {"ids": [i for i, _ in rows], "metadatas": [m for _, m in rows]}


def _wanted(where):
    """Flatten ``{"$and": [{"k": {"$eq": v}}, ...]}`` into ``{k: v}`` (source_id included)."""
    clauses = where.get("$and") or [where]
    return {k: cond["$eq"] for clause in clauses for k, cond in clause.items()}


def _indexer(collection, page_size, monkeypatch):
    monkeypatch.setattr(code_indexer, "PAGE", page_size)
    indexer = CodeIndexer.__new__(CodeIndexer)
    indexer._collection = collection
    indexer._source_id = "src"
    return indexer


def _graph(nodes, edges, resolved):
    rows = [(f"n{i}", {"source_id": "src", "record_type": "node", "node_kind": "function"}) for i in range(nodes)]
    for i in range(edges):
        flag = "true" if i < resolved else "false"
        rows.append((f"e{i}", {"source_id": "src", "record_type": "edge", "resolved": flag}))
    return rows


@pytest.mark.asyncio
async def test_counts_match_a_graph_larger_than_one_page_and_every_read_is_limited(monkeypatch):
    col = _PagedCollection(_graph(nodes=23, edges=17, resolved=6))
    counts = await _indexer(col, 5, monkeypatch)._count_graph_records()
    assert counts == (23, 17, 6)
    assert len(col.calls) > 2 and all("limit" in c and "offset" in c for c in col.calls)


@pytest.mark.asyncio
async def test_a_mid_scan_failure_returns_none_never_a_partial_count(monkeypatch):
    col = _PagedCollection(_graph(nodes=23, edges=17, resolved=6), fail_at_call=3)
    assert await _indexer(col, 5, monkeypatch)._count_graph_records() is None


@pytest.mark.asyncio
async def test_the_seed_reads_pages_and_keeps_only_node_ids(monkeypatch):
    rows = [(f"n{i}", {"source_id": "src", "source": "autobot_code", "node_kind": "function"}) for i in range(12)]
    rows.append(("edge-doc", {"source_id": "src", "source": "autobot_code"}))
    col = _PagedCollection(rows)
    seeded = await _indexer(col, 5, monkeypatch)._seed_known_ids_from_collection()
    assert seeded == {f"n{i}" for i in range(12)}
    assert len(col.calls) == 3 and all("limit" in c for c in col.calls)


@pytest.mark.asyncio
async def test_a_seed_failure_is_a_warning_and_an_empty_set(monkeypatch):
    col = _PagedCollection([("n0", {"source_id": "src", "source": "autobot_code", "node_kind": "f"})], fail_at_call=1)
    assert await _indexer(col, 5, monkeypatch)._seed_known_ids_from_collection() == set()
