# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The map and the neighbour list of the explorer (#17570): the cap, who may read what, and the order.

The ownership manager is the real ``KnowledgeOwnership``, so the read decision is the product's own.
"""

import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import HTTPException

from api import knowledge_chroma
from api.schemas_knowledge_chroma import CollectionProjectionRequest
from autobot_shared.ssot_config import config
from knowledge import search_filters, tenant_groups, vector_view
from knowledge.ownership import KnowledgeOwnership

ADMIN = {"username": "root", "user_id": "root", "role": "admin"}
ALICE = {"username": "alice", "user_id": "alice", "role": "user"}


def _row(row_id: str, x: float, y: float = 0.0, **meta) -> dict:
    meta = {"owner_id": "root", "visibility": "system", **meta}
    return {"id": row_id, "embedding": [x, y, x * y], "metadata": meta, "document": f"text of {row_id}"}


class _Collection:
    """The parts of a Chroma collection the two routes read; embeddings come back as numpy, as Chroma does."""

    def __init__(self, rows: list) -> None:
        self.rows = rows

    async def count(self) -> int:
        return len(self.rows)

    async def get(self, ids=None, include=None, limit=None, offset=None):
        found = [row for row in self.rows if ids is None or row["id"] in ids]
        found = found[offset or 0 :][: limit or len(found)]
        return {
            "ids": [row["id"] for row in found],
            "embeddings": np.array([row["embedding"] for row in found]),
            "metadatas": [row["metadata"] for row in found],
            "documents": [row["document"] for row in found],
        }

    async def query(self, query_embeddings, n_results, where=None, include=None):
        ranked = sorted(self.rows, key=lambda row: math.dist(row["embedding"], query_embeddings[0]))[:n_results]
        return {
            "ids": [[row["id"] for row in ranked]],
            "metadatas": [[row["metadata"] for row in ranked]],
            "documents": [[row["document"] for row in ranked]],
            "distances": [[math.dist(row["embedding"], query_embeddings[0]) for row in ranked]],
        }


@pytest.fixture
def serve(monkeypatch):
    """Serve one collection of *rows* to the routes."""

    def arrange(rows: list) -> None:
        client = AsyncMock()
        client.get_collection = AsyncMock(return_value=_Collection(rows))
        kb = SimpleNamespace(ownership_manager=KnowledgeOwnership(None))
        monkeypatch.setattr(knowledge_chroma, "get_async_chromadb_client", AsyncMock(return_value=client))
        monkeypatch.setattr(knowledge_chroma, "get_or_create_knowledge_base", AsyncMock(return_value=kb))
        monkeypatch.setattr(search_filters, "audit_admin_read", AsyncMock(return_value=True))
        monkeypatch.setattr(tenant_groups, "team_ids_of", AsyncMock(return_value=[]))

    return arrange


async def _map(user: dict = ADMIN, method: str = "pca"):
    body = CollectionProjectionRequest(method=method)
    return await knowledge_chroma.project_chroma_collection("docs", body, MagicMock(), _=True, current_user=user)


async def _near(row_id: str, k: int = 10, user: dict = ADMIN):
    return await knowledge_chroma.list_chroma_neighbours("docs", row_id, MagicMock(), k=k, _=True, current_user=user)


async def test_the_sample_is_capped_and_the_answer_says_so(serve, monkeypatch):
    monkeypatch.setattr(vector_view, "PROJECTION_SAMPLE_CAP", 20)
    serve([_row(f"r{i}", float(i), float(i % 7)) for i in range(100)])

    found = await _map()

    assert (found.sample_size, found.sample_cap, found.total, len(found.points)) == (20, 20, 100, 20)
    assert any(int(point.id[1:]) >= 90 for point in found.points), "the sample must reach the newest rows"


async def test_an_unreadable_row_is_neither_placed_nor_shapes_the_map(serve):
    mine = [_row("a", 0.0, 1.0, owner_id="alice", visibility="private"), _row("s", 2.0), _row("t", 5.0, 3.0)]
    theirs = _row("b", 900.0, -900.0, owner_id="bob", visibility="private")

    serve(mine)
    alone = await _map(ALICE)
    serve([*mine, theirs])
    beside = await _map(ALICE)

    assert [point.id for point in beside.points] == ["a", "s", "t"]
    assert beside.sample_size == 3
    assert [(p.x, p.y) for p in beside.points] == [(p.x, p.y) for p in alone.points]


async def test_a_quarantined_fact_is_left_out_even_for_an_administrator(serve):
    held = _row("q", 0.1, collection=config.research_quarantine_collection)
    serve([_row("a", 0.0), held, _row("b", 1.0), _row("c", 2.0)])

    assert [point.id for point in (await _map()).points] == ["a", "b", "c"]
    assert [row.id for row in (await _near("a")).neighbours] == ["b", "c"]
    with pytest.raises(HTTPException) as refused:
        await _near("q")
    assert refused.value.status_code == 404


async def test_fewer_than_three_vectors_give_no_map(serve):
    serve([_row("a", 0.0), _row("b", 1.0)])

    found = await _map()

    assert (found.points, found.sample_size, found.total, found.min_points) == ([], 2, 2, 3)


async def test_three_vectors_are_enough_for_the_other_method(serve):
    serve([_row("a", 0.0), _row("b", 1.0), _row("c", 5.0, 2.0)])

    found = await _map(method="tsne")

    assert len(found.points) == 3
    assert all(math.isfinite(point.x) and math.isfinite(point.y) for point in found.points)


@pytest.mark.parametrize("method", ["pca", "tsne"])
async def test_documents_that_are_all_alike_sit_on_one_spot(serve, method):
    serve([_row(row_id, 1.0, 2.0) for row_id in "abcd"])

    assert {(point.x, point.y) for point in (await _map(method=method)).points} == {(0.0, 0.0)}


async def test_an_unknown_collection_is_not_found(serve, monkeypatch):
    serve([])
    client = AsyncMock()
    client.get_collection = AsyncMock(side_effect=ValueError("Collection docs does not exist."))
    monkeypatch.setattr(knowledge_chroma, "get_async_chromadb_client", AsyncMock(return_value=client))

    for call in (_map(), _near("a")):
        with pytest.raises(HTTPException) as missing:
            await call
        assert missing.value.status_code == 404


async def test_neighbours_come_closest_first_and_stop_at_k(serve):
    serve([_row("start", 0.0), _row("far", 9.0), _row("near", 1.0), _row("middle", 4.0)])

    found = await _near("start", k=2)

    assert [row.id for row in found.neighbours] == ["near", "middle"]
    assert [row.distance for row in found.neighbours] == [1.0, 4.0]


async def test_a_row_the_caller_may_not_read_answers_like_an_absent_one(serve):
    private = _row("b", 0.0, owner_id="bob", visibility="private")
    serve([private, _row("s", 1.0)])

    answers = []
    for row_id in ("b", "nothing"):
        with pytest.raises(HTTPException) as refused:
            await _near(row_id, user=ALICE)
        answers.append((refused.value.status_code, refused.value.detail))

    assert answers[0] == answers[1] == (404, "Document not found")
    assert [row.id for row in (await _near("s", user=ALICE)).neighbours] == []
