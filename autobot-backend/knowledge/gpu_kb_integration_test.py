#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""GPU semantic chunker + knowledge base integration (#13563).

Both tests here used to be unfailable. Each wrapped its body in a bare
``except Exception`` and returned ``True``/``False``; pytest ignores a test's
return value, so every run reported success no matter what happened. That hid
two real defects for as long as the file has existed:

* ``test_chunker_optimization`` imported ``get_semantic_chunker`` from
  ``knowledge_base``, which **never exported it** — the module re-exports only
  ``KnowledgeBase``, ``get_knowledge_base``, ``EmbeddingCache``,
  ``get_embedding_cache`` and ``_sanitize_metadata_for_chromadb``. The import
  raised ``ImportError`` on every run and the ``except`` swallowed it. The real
  accessor lives in ``utils.semantic_chunker_gpu``.
* ``test_kb_stats`` called the coroutine ``get_knowledge_base()`` without
  ``await`` (#13563), so it used a coroutine object as if it were the knowledge
  base. Same defect class as the two fixed under #13551.

They now assert instead of returning, so a regression fails the run.
"""

import sys

import pytest

from autobot_shared.live_service_probe import require_real_redis_client
from utils.semantic_chunker_gpu import get_gpu_semantic_chunker


@pytest.fixture(autouse=True)
def _require_real_redis(request) -> None:
    """Skip a marked test when a knowledge base cannot be built here (#14930, #14932).

    ``get_knowledge_base()`` needs a real Redis client and a real chromadb. A run
    that sets ``AUTOBOT_LIVE_TESTS``, as the marker tests workflow does, gives an
    ``integration`` item the real client; any other run keeps the backend
    conftest's stand-in. That conftest stubs chromadb in every run (#MVA-1119),
    so the marked test still skips under it.

    Both conditions are structural (is the real module installed?), not the
    test's own failure: a knowledge base that fails to initialise with both
    installed fails the test, which is the point.

    Scoped to ``integration``-marked items only. Both files in this directory
    pair the marked test with a hermetic one that needs no Redis at all and runs
    on the PR unit gate; guarding those too would silently disable a passing
    gate test, which is the same class of damage this change exists to undo.
    """
    if request.node.get_closest_marker("integration") is None:
        return
    require_real_redis_client("the knowledge base")
    chromadb = sys.modules.get("chromadb")
    if chromadb is not None and not isinstance(vars(chromadb).get("__file__"), str):
        pytest.skip("the knowledge base needs a real chromadb, and the backend conftest stubs it (#MVA-1119)")


# Long enough that chunking has something to divide, short enough to stay fast.
SAMPLE_TEXT = (
    "AutoBot is an advanced Linux administration platform designed for intelligent automation. "
    "The system utilizes AI technologies to manage Linux environments efficiently. "
    "Through machine learning and natural language processing it interprets system requirements. "
    "The platform provides autonomous decision-making for routine administrative tasks. "
    "Security and reliability are paramount in its architectural design. "
) * 3


async def test_chunker_optimization():
    """The GPU chunker is reachable and actually chunks text.

    Hermetic: ``get_gpu_semantic_chunker()`` needs no Redis and no ChromaDB, so
    this belongs on the PR unit gate. Verified by running it against a clean
    environment where ``get_knowledge_base()`` fails.
    """
    chunker = get_gpu_semantic_chunker()

    # The GPU implementation is what this file exists to cover — assert the
    # identity rather than accepting whatever the factory happens to return.
    assert type(chunker).__name__ == "GPUSemanticChunker"
    assert hasattr(chunker, "gpu_batch_size")
    assert hasattr(chunker, "get_performance_stats")

    chunks = await chunker.chunk_text(SAMPLE_TEXT)

    assert chunks, "chunker returned no chunks for a multi-sentence document"
    assert all(chunk.content for chunk in chunks), "a chunk was produced with empty content"


@pytest.mark.integration
async def test_kb_stats():
    """Knowledge base statistics are reachable and well-formed.

    Requires a fully initialised KnowledgeBase (Redis ``knowledge`` database plus
    ChromaDB): without one ``get_knowledge_base()`` raises
    ``RuntimeError: Failed to initialize knowledge base``. It cannot run on the
    PR unit gate, so it is marked ``integration`` — the same treatment
    ``kb_optimization_test.py`` received under #13551.
    """
    from knowledge_base import get_knowledge_base

    kb = await get_knowledge_base()
    stats = await kb.get_stats()

    assert isinstance(stats, dict)
    for key in ("total_vectors", "total_chunks", "total_documents"):
        assert key in stats, f"stats missing '{key}'"
        assert isinstance(stats[key], int), f"stats['{key}'] is not an int"
