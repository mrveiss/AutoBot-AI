# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The collection a context reindex works on, what it writes there, and what its failures tell the client (#23802).

A reindex works on one collection: the one the knowledge base is using. Only for that one is the model that
made its vectors known, so no other name is opened. It is opened in the store the knowledge base uses
(``memory.chromadb.path``), and never created. Every enriched chunk gets an embedding from the knowledge
base's own model; ChromaDB is never left to make one, because it would use its library default. Each failure
is raised with a fixed text that is safe to show: the cause goes to the log only.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import Any, Iterator

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from knowledge.backends import get_async_default_client
from knowledge.embedding_space_binding import BoundSpace, current_space
from knowledge.ingest_sanitize import sanitize_fact_content
from knowledge.long_fact_embedding import embed_in_windows, window_metadata
from knowledge.own_store import is_separate_store, own_store_path
from knowledge.pipeline.models.chunk import ProcessedChunk
from knowledge.reindex_source import (
    CONTEXT_GROUP_FIELD,
    Fetch,
    ReadChunk,
    context_group,
    read_chunks,
    unchanged,
)
from knowledge.retrieval_invalidation import invalidates_retrieval_caches
from knowledge.utils import sanitize_metadata_for_chromadb

logger = get_logger(__name__)


class ReindexFailed(RuntimeError):
    """The reindex cannot go on, or did not finish cleanly; the message is safe to show."""

    status: int | None = None  # set when the route can answer with it before a task is started


class CollectionRefused(ReindexFailed):
    """The name is not the collection the knowledge base is using."""

    status = 400


class CollectionMissing(ReindexFailed):
    """The knowledge base's store holds no such collection."""

    status = 404


class KnowledgeBaseNotRunning(ReindexFailed):
    """No knowledge base in this process, so neither the collection nor its model is known."""

    status = 503


def reindex_failure_text(exc: BaseException) -> str:
    """What the task's error says about *exc*: a reindex failure's own words, else a fixed line."""
    return str(exc) if isinstance(exc, ReindexFailed) else "The reindex failed; see the server log."


@contextmanager
def reindex_step(failure: str) -> Iterator[None]:
    """Run one step of a reindex; whatever it raises becomes ``ReindexFailed(failure)``."""
    try:
        yield
    except ReindexFailed:
        raise
    except Exception as exc:
        logger.error("%s %s", failure, describe_failure(exc))
        raise ReindexFailed(failure) from exc


async def _bound_space() -> BoundSpace:
    """The collection and model the running knowledge base uses, as its write path reads them."""
    from knowledge_factory import peek_knowledge_base

    kb = peek_knowledge_base()
    if kb is None:
        raise KnowledgeBaseNotRunning("The knowledge base is not running, so nothing can be reindexed.")
    return await current_space(kb)


async def bound_collection_name() -> str:
    """The collection a request without a name means; empty while the knowledge base is not running."""
    try:
        return (await _bound_space()).collection
    except KnowledgeBaseNotRunning:
        return ""


async def open_reindex_collection(name: str) -> Any:
    """The knowledge base's collection *name*; refuses any other name and never creates one."""
    with reindex_step(f"Collection '{name}' could not be opened."):
        if name != (await _bound_space()).collection:
            raise CollectionRefused(
                f"The reindex only handles the knowledge base's own collection in use, not '{name}'. "
                "Nothing was created."
            )
        path = own_store_path()
        separate = await asyncio.to_thread(is_separate_store, path)
        client = await get_async_default_client(**({"db_path": path} if separate else {}))
        collection = await client.get_collection_or_none(name)
    if collection is None:
        raise CollectionMissing(f"Collection '{name}' does not exist. Nothing was created.")
    return collection


async def reindex_refusal(name: str) -> ReindexFailed | None:
    """What the route answers instead of starting a task; any other failure is left for the task to record."""
    try:
        await open_reindex_collection(name)
    except ReindexFailed as exc:
        return exc if exc.status else None
    return None


def _text_to_embed(chunk: ProcessedChunk, read: ReadChunk) -> str | None:
    """Context plus stored text, both redacted, for a chunk that got a context. Neither is written."""
    if not chunk.metadata.get("has_context"):
        return None
    owned = dict(read.record)
    context, _stamps = sanitize_fact_content(str(chunk.metadata.get("contextual_text") or ""), dict(owned))
    if not context:
        return None
    original, _stamps = sanitize_fact_content(read.text, dict(owned))
    return f"{context}\n\n{original}"


def _written_metadata(read: ReadChunk, text: str) -> dict:
    """The row keys an enriched chunk gets; an update of its fact reads them to tell whether the context holds."""
    marks = {"has_context": True, CONTEXT_GROUP_FIELD: context_group(read.record)}
    return sanitize_metadata_for_chromadb({**marks, **window_metadata(text)})


async def _embeddings(texts: list[str], model: str) -> list:
    """One vector per text, made as the knowledge base embeds a fact; an empty one marks a failure."""
    from knowledge.facts import _generate_embedding_with_npu_fallback

    return [await embed_in_windows(_generate_embedding_with_npu_fallback, text, model_name=model) for text in texts]


@invalidates_retrieval_caches("chunks_enriched")
async def write_enriched_chunks(collection: Any, enriched: list, fetch: Fetch) -> tuple[int, int]:
    """Re-embed *enriched* ``(chunk as read, enriched chunk)`` pairs with context; return ``(written, changed)``.

    Each is embedded as context plus text, with the knowledge base's model. Only the vector, ``has_context``,
    the group the context was written for and the window keys are written: the stored text stays, and no
    generated text is stored. A chunk or fact that changed since it was read is left alone. For the others it
    is all or none: when one embedding cannot be made, or is not as long as the stored vector, nothing is
    written. The write is ``update``, which cannot bring a deleted chunk back; it runs under the collection's
    shared write lease and takes no fact claim (``knowledge.fact_claim``), so a change between the re-read and
    the write is not excluded.
    """
    ready = [(read, text) for read, chunk in enriched if (text := _text_to_embed(chunk, read))]
    if not ready:
        return 0, 0
    space = await _bound_space()
    if space.collection != collection.name:
        raise ReindexFailed("The knowledge base moved to another collection during the reindex.")
    vectors = await _embeddings([text for _, text in ready], space.model)
    now = {c.row_id: c for c in await read_chunks(collection, [r.row_id for r, _ in ready], fetch)}
    kept = [
        (read, text, vector) for (read, text), vector in zip(ready, vectors) if unchanged(read, now.get(read.row_id))
    ]
    changed = len(ready) - len(kept)
    if not kept:
        return 0, changed
    if any(not vector or len(vector) != now[read.row_id].length for read, _, vector in kept):
        logger.error("No usable embedding from model %s for %d chunks; nothing written", space.model, len(kept))
        return 0, changed
    await collection.update(
        ids=[read.row_id for read, _, _ in kept],
        metadatas=[_written_metadata(read, text) for read, text, _ in kept],
        embeddings=[vector for _, _, vector in kept],
    )
    return len(kept), changed
