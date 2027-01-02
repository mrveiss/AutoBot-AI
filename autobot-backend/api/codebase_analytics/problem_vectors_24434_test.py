# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24434: found problems get their vectors the way functions and classes do, and never as zeros (#23902)."""

from unittest.mock import AsyncMock

import pytest

from api.codebase_analytics import problem_storage


def _problems(count: int) -> list:
    return [{"type": "smell", "file_path": f"f{i}.py", "line": i} for i in range(count)]


async def _stored(monkeypatch, embed, count: int = 5) -> AsyncMock:
    """Write ``count`` problems in chunks of two with ``embed`` as the shared embedder; return the collection."""
    monkeypatch.setattr(problem_storage, "CHROMADB_BATCH_SIZE", 2)
    monkeypatch.setattr(problem_storage, "CHROMADB_EMBEDDING_MODE", "precompute")
    monkeypatch.setattr(problem_storage, "_generate_batch_embeddings", embed)
    collection, progress = AsyncMock(), AsyncMock()
    await problem_storage._store_problems_batch_to_chromadb(
        collection, _problems(count), 0, source_id="src", progress_callback=progress
    )
    assert progress.await_count == collection.upsert.await_count
    return collection


@pytest.mark.asyncio
async def test_each_chunk_is_written_with_the_vectors_computed_for_its_documents(monkeypatch):
    asked = []

    async def embed(documents):
        asked.append(documents)
        return [[float(len(asked)), float(i + 1)] for i in range(len(documents))]

    collection = await _stored(monkeypatch, embed)

    writes = [call.kwargs for call in collection.upsert.await_args_list]
    assert [write["documents"] for write in writes] == asked
    assert [write["embeddings"] for write in writes] == [
        [[1.0, 1.0], [1.0, 2.0]],
        [[2.0, 1.0], [2.0, 2.0]],
        [[3.0, 1.0]],
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        lambda documents: [[0.0, 0.0] for _ in documents],  # a failed batch of the shared path (#23902)
        lambda documents: [[1.0, 0.0]] * (len(documents) - 1),
        lambda documents: [],  # no model could be loaded
    ],
)
async def test_unusable_vectors_are_never_written(monkeypatch, answer):
    async def embed(documents):
        return answer(documents)

    collection = await _stored(monkeypatch, embed)

    assert [call.kwargs["embeddings"] for call in collection.upsert.await_args_list] == [None, None, None]


@pytest.mark.asyncio
async def test_an_embedder_that_raises_does_not_lose_the_chunk(monkeypatch):
    collection = await _stored(monkeypatch, AsyncMock(side_effect=RuntimeError("worker gone")))

    assert [call.kwargs["embeddings"] for call in collection.upsert.await_args_list] == [None, None, None]
