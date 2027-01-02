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
from services.knowledge.doc_index_lease import writing_under_lease
from services.knowledge.sync_queue_in_work import raise_if_claim_lost, writing_under_claim

logger = get_logger(__name__)

BASE_ID_LENGTH = DOC_ID_LENGTH
chunk_base_id = doc_chunk_id  # the one definition lives in knowledge.chunk_identity (#18142)


def existing_ids(collection: Any, rel_path: str) -> Set[str]:
    """Ids currently stored for *rel_path* (read before the re-index starts)."""
    from utils.chromadb_client import get_all_paginated

    got = get_all_paginated(collection, where={"file_path": rel_path}, include=["metadatas"])
    return set(got.get("ids") or [])


def _delete_rows(collection: Any, ids: List[str]) -> None:
    """In a thread, and some time after the last look at the claim: refused once another worker may have the file."""
    with writing_under_claim(), writing_under_lease():
        collection.delete(ids=ids)


async def drop_stale_chunks(
    collection: Any, rel_path: str, old_ids: Set[str], stored_ids: Set[str], failed_bases: Iterable[str]
) -> int:
    """Delete old ids this run did not store, sparing those of chunks of which nothing was stored.

    What the run stored comes from its own store calls: a row may since carry another writer's mark.
    """
    spared = set(failed_bases)
    stale: List[str] = [i for i in old_ids - stored_ids if i[:BASE_ID_LENGTH] not in spared]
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
    row ids it stored, and raises when the model or the store refused one.
    """
    old_ids = await asyncio.to_thread(existing_ids, collection, rel_path)
    run_token = uuid.uuid4().hex
    pieces, stored = prepare(run_token), set()
    for batch in batches(pieces):
        await raise_if_claim_lost()  # a queue worker that lost the document writes nothing more (#24247)
        stored |= await asyncio.to_thread(store_batch, batch)
    stored_bases = {row_id[:BASE_ID_LENGTH] for row_id in stored}
    failed = [piece.base for piece in pieces if piece.base not in stored_bases]
    await raise_if_claim_lost()
    await drop_stale_chunks(collection, rel_path, old_ids, stored, failed)
    return len(pieces) - len(failed)
