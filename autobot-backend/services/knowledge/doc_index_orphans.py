# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Drop a re-indexed file's stale chunks only after its new chunks are stored (#17530).

Chunk ids hash the section name, so a renamed section leaves an orphan. Deleting the
file's rows *before* embedding lost the old rows whenever an embed failed; instead the
old ids are read first and only those the new run did not rewrite are removed.
"""

import asyncio
import uuid
from typing import Any, Callable, Iterable, List, Set

from autobot_shared.async_compat import finish_through_cancel
from autobot_shared.logging_manager import get_logger
from knowledge.chunk_identity import DOC_ID_LENGTH, doc_chunk_id
from knowledge.retrieval_invalidation import invalidates_retrieval_caches
from services.knowledge.doc_index_batches import Piece, batches
from services.knowledge.sync_queue_in_work import raise_if_claim_lost, writing_under_claim

logger = get_logger(__name__)

BASE_ID_LENGTH = DOC_ID_LENGTH
chunk_base_id = doc_chunk_id  # the one definition lives in knowledge.chunk_identity (#18142)


def _ids_for(collection: Any, rel_path: str, run_token: str | None = None) -> Set[str]:
    """Ids of the file's rows; with *run_token*, only the rows that run wrote."""
    from utils.chromadb_client import get_all_paginated

    got = get_all_paginated(collection, where={"file_path": rel_path}, include=["metadatas"])
    ids = got.get("ids") or []
    metas = got.get("metadatas") or [{}] * len(ids)
    return {i for i, m in zip(ids, metas) if run_token is None or (m or {}).get("index_run") == run_token}


def existing_ids(collection: Any, rel_path: str) -> Set[str]:
    """Ids currently stored for *rel_path* (read before the re-index starts)."""
    return _ids_for(collection, rel_path)


def _delete_rows(collection: Any, ids: List[str]) -> None:
    """In a thread, and some time after the last look at the claim: refused once another worker may have the file."""
    with writing_under_claim():
        collection.delete(ids=ids)


async def drop_stale_chunks(
    collection: Any, rel_path: str, old_ids: Set[str], run_token: str, failed_bases: Iterable[str]
) -> int:
    """Delete old ids this run did not rewrite, sparing those of chunks whose embed failed."""
    written = await asyncio.to_thread(_ids_for, collection, rel_path, run_token)
    spared = set(failed_bases)
    stale: List[str] = [i for i in old_ids - written if i[:BASE_ID_LENGTH] not in spared]
    if stale:
        await asyncio.to_thread(_delete_rows, collection, stale)
        logger.info("Dropped %d stale chunk(s) of %s", len(stale), rel_path)
    return len(stale)


@invalidates_retrieval_caches("docs_collection_recreated")
async def _bump_after_recreate() -> None:
    """Invalidate cached retrievals once a dimension-mismatch recreate ends, even when it raised (#20992)."""


async def resolve_collection(indexer: Any, model_name: str, embed_dim: Any) -> Any:
    """Run the indexer's sync collection resolve; a dimension-mismatch recreate invalidates caches (#20992).

    ``_handle_dim_mismatch`` deletes the collection and sets ``_needs_reindex`` from a worker thread, so
    the await-able invalidation lives here. It runs when the resolve recreated the collection (also if the
    create then failed) and regardless of how many files the forced re-index later finds.
    """
    prior, indexer._needs_reindex = indexer._needs_reindex, False
    resolve = asyncio.to_thread(indexer._resolve_collection, model_name, embed_dim)
    try:
        # A thread cannot be interrupted: a cancel waits for it, so the flag is read once it has stopped.
        resolved = await finish_through_cancel(resolve, name="docs collection resolve")
    except BaseException:
        await _bump_if_recreated(indexer, prior, keep_error=True)
        raise
    await _bump_if_recreated(indexer, prior, keep_error=False)
    return resolved


async def _bump_if_recreated(indexer: Any, prior: bool, *, keep_error: bool) -> None:
    """Restore the reindex flag and invalidate if the resolve recreated the collection.

    With *keep_error* the resolve itself failed: an invalidation failure is logged, never raised over the
    resolve's own (root-cause) exception.
    """
    recreated = indexer._needs_reindex
    indexer._needs_reindex = prior or recreated
    if not recreated:
        return
    try:
        await _bump_after_recreate()
    except Exception:
        if not keep_error:
            raise
        logger.exception("Cache invalidation after the docs-collection recreate failed")


@invalidates_retrieval_caches("docs_collection_dropped")
async def drop_collection(client: Any, name: str) -> None:
    """Delete the docs collection; cached retrievals of its chunks are invalidated even if this raises (#20958)."""
    await asyncio.to_thread(client.delete_collection, name)


@invalidates_retrieval_caches("doc_indexed")
async def reindex_file(
    collection: Any,
    prepare: Callable[[str], List[Piece]],
    store_batch: Callable[[List[Piece]], Set[str]],
    rel_path: str,
) -> int:
    """Store every piece of *rel_path* in batches, then drop its stale rows; returns how many were stored.

    *prepare* gets the run's token and returns the pieces; *store_batch* blocks and returns the
    chunk ids it stored.
    """
    old_ids = await asyncio.to_thread(existing_ids, collection, rel_path)
    run_token = uuid.uuid4().hex
    pieces, stored = prepare(run_token), set()
    for batch in batches(pieces):
        await raise_if_claim_lost()  # a queue worker that lost the document writes nothing more (#24247)
        stored |= await asyncio.to_thread(store_batch, batch)
    failed = [piece.base for piece in pieces if piece.base not in stored]
    await raise_if_claim_lost()
    await drop_stale_chunks(collection, rel_path, old_ids, run_token, failed)
    return len(pieces) - len(failed)
