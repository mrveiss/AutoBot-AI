# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Build or load the per-collection IVFPQ indexes of a ``HybridVectorSearch`` (#8357, #23426).

Moved out of ``HybridVectorSearch._initialize_impl``: the build reads every
vector of a large collection, which must never happen inside a request or a
health probe.  It now runs only from the startup task in
``initialization/ivfpq_warmup.py``.

For each collection with at least ``ivfpq_min_vectors`` rows: a persisted index
is loaded from disk (no vector read); otherwise one is trained on a bounded
sample and filled page by page (never a limit-less ``collection.get``), then
persisted under the SSOT data directory.  The code-graph collection is skipped:
it is not a knowledge-base search target.
"""

from __future__ import annotations

import asyncio
from typing import Any

from autobot_shared.logging_manager import get_logger
from utils.chroma_paging import EMBEDDING_PAGE_SIZE, iter_collection_pages, iter_sample_pages, threaded_read
from utils.faiss_ivfpq_builder import IVFPQ_TRAIN_SAMPLE

logger = get_logger(__name__)


def _excluded_collection_names() -> frozenset[str]:
    """Collections the IVFPQ build never touches. Imported on use: the analytics package init is heavy (#17254)."""
    from api.codebase_analytics.storage import code_graph_collection_name  # noqa: PLC0415

    return frozenset({code_graph_collection_name()})


async def _build_one(search: Any, name: str) -> None:
    """Load or build the IVFPQ index of one collection and hand it to ``search``; raises when the build failed.

    A collection too small to index, or one the builder finds nothing to train on (None), is skipped, not failed:
    a retry would read it again for the same result.  A build error propagates to ``build_ivfpq_indexes``, which
    records the collection as failed so the bounded retry covers it.
    """
    from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder  # noqa: PLC0415

    config = search.config
    collection = await asyncio.to_thread(search.chromadb.get_collection, name)
    count = await asyncio.to_thread(collection.count)
    if count < config.ivfpq_min_vectors:
        logger.debug("IVFPQ startup: skipping %s (%d < %d vectors)", name, count, config.ivfpq_min_vectors)
        return
    builder = FAISSIVFPQBuilder(dim=config.embedding_dim, index_dir=config.ivfpq_index_dir, collection_name=name)
    index = await builder.load_verified(count)
    if index is None:
        read = threaded_read(collection.get)
        index = await builder.train_and_build_paged(
            lambda: iter_collection_pages(read, page_size=EMBEDDING_PAGE_SIZE, include=["embeddings"]),
            lambda: iter_sample_pages(
                read, total=count, page_size=EMBEDDING_PAGE_SIZE, sample=IVFPQ_TRAIN_SAMPLE, include=["embeddings"]
            ),
        )
    if index is None:
        logger.info("IVFPQ startup: nothing to build for collection '%s'; skipped", name)
        return
    search.set_ivfpq_index(name, index)
    logger.info("IVFPQ startup: index ready for collection '%s' (%d vectors)", name, count)


async def build_ivfpq_indexes(search: Any) -> list[str]:
    """Build or load a FAISSIVFPQBuilder index for each large ChromaDB collection; returns the names that failed.

    A retry of the whole call rebuilds only those: the others load their verified persisted index, no vector read.
    """
    try:
        collections = await asyncio.to_thread(search.chromadb.list_collections)
    except Exception as exc:
        logger.warning("IVFPQ startup: could not list collections (%s)", exc)
        raise
    excluded = _excluded_collection_names()
    failed: list[str] = []
    for coll in collections:
        name = coll.name if hasattr(coll, "name") else str(coll)
        if name in excluded:
            logger.debug("IVFPQ startup: skipping %s (code graph is not a search target)", name)
            continue
        try:
            await _build_one(search, name)
        except Exception as exc:
            logger.warning("IVFPQ startup: failed for collection '%s' (%s)", name, exc)
            failed.append(name)
    return failed
