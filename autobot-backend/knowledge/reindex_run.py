# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The enrichment pass of a context reindex: one summary per document and set of readers (#23802).

The ids are grouped over all batches first. A group's summary is made from all of its chunks, those already
enriched included, so it does not depend on what a batch or an earlier run happened to hold. Only the chunks
not yet enriched are written, a batch at a time.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple
from uuid import NAMESPACE_OID, uuid5

from autobot_shared.logging_manager import get_logger
from knowledge.ingest_sanitize import sanitize_fact_content
from knowledge.pipeline.base import PipelineContext
from knowledge.pipeline.cognifiers.context_generator import ContextGeneratorCognifier
from knowledge.pipeline.models.chunk import ProcessedChunk
from knowledge.reindex_collection import ReindexFailed, reindex_step, write_enriched_chunks
from knowledge.reindex_source import SKIP_CHANGED, Fetch, ReadChunk, chunk_skip_reason, group_key, read_chunks

logger = get_logger(__name__)


class Pass(NamedTuple):
    """What one reindex pass works with."""

    collection: Any
    cognifier: ContextGeneratorCognifier
    size: int
    fetch: Fetch
    state: dict


def _slices(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _skip(state: dict, reason: str, count: int = 1) -> None:
    if count:
        state["skipped"][reason] = state["skipped"].get(reason, 0) + count


async def _grouped_ids(run: Pass, row_ids: list, targets: set) -> dict:
    """``{group key: row ids}`` over every batch, counting the *targets* that are left out.

    Raises when any batch cannot be read: its chunks could belong to any document, so no summary would be whole.
    """
    groups: dict[tuple, list] = {}
    seen: set = set()
    with reindex_step("The chunks or their fact records could not all be read, so nothing was enriched."):
        for batch in _slices(row_ids, run.size):
            for chunk in await read_chunks(run.collection, batch, run.fetch):
                reason = chunk_skip_reason(chunk)
                if not reason:
                    groups.setdefault(group_key(chunk.record), []).append(chunk.row_id)
                if chunk.row_id in targets:
                    seen.add(chunk.row_id)
                    if reason:
                        _skip(run.state, reason)
    _skip(run.state, SKIP_CHANGED, len(targets - seen))
    return groups


def _position(chunk: ReadChunk) -> tuple[int, str]:
    """Where *chunk* stands in its document, then its id, so the order never depends on the batches."""
    try:
        return int(chunk.record.get("chunk_index") or 0), chunk.row_id
    except (TypeError, ValueError):
        return 0, chunk.row_id


async def _group_chunks(run: Pass, key: tuple, row_ids: list) -> list[ReadChunk]:
    """The group's chunks read again, in document order, without any that left the group since."""
    held: list[ReadChunk] = []
    for batch in _slices(row_ids, run.size):
        chunks = await read_chunks(run.collection, batch, run.fetch)
        held.extend(c for c in chunks if chunk_skip_reason(c) is None and group_key(c.record) == key)
    return sorted(held, key=_position)


def _context(key: tuple, chunks: list[ReadChunk]) -> PipelineContext:
    """What the context generator reads: the redacted text of each chunk, under an id made from the group key.

    An enriched chunk is read from its fact record, as its row may carry an earlier context.
    """
    context = PipelineContext()
    context.document_id = uuid5(NAMESPACE_OID, json.dumps(key))
    for index, chunk in enumerate(chunks):
        source = chunk.recorded_text if chunk.metadata.get("has_context") else chunk.text
        text, _stamps = sanitize_fact_content(source or "", dict(chunk.record))
        context.chunks.append(ProcessedChunk(content=text, document_id=context.document_id, chunk_index=index))
    return context


async def _enrich_group(run: Pass, key: tuple, row_ids: list, targets: set) -> None:
    """One summary for the group, then its *targets* enriched and written batch by batch."""
    held = await _group_chunks(run, key, row_ids)
    todo = [c for c in held if c.row_id in targets and not c.metadata.get("has_context")]
    _skip(run.state, SKIP_CHANGED, len(targets.intersection(row_ids)) - len(todo))
    if not todo:
        return
    context = _context(key, held)
    summary = await run.cognifier.summarize(context)
    pieces = {chunk.row_id: piece for chunk, piece in zip(held, context.chunks)}
    for batch in _slices(todo, run.size):  # a cancel keeps the batches already written
        await run.cognifier.enrich([pieces[c.row_id] for c in batch], summary)
        written, changed = await write_enriched_chunks(
            run.collection, [(c, pieces[c.row_id]) for c in batch], run.fetch
        )
        run.state["enriched_count"] += written
        _skip(run.state, SKIP_CHANGED, changed)


async def enrich_collection(run: Pass, row_ids: list, target_ids: list) -> None:
    """Enrich *target_ids*, reading *row_ids* for their documents; raises when any was neither written nor skipped."""
    targets = set(target_ids)
    groups = await _grouped_ids(run, row_ids, targets)
    for key, ids in groups.items():
        if targets.isdisjoint(ids):
            continue
        try:
            await _enrich_group(run, key, ids, targets)
        except ReindexFailed:
            raise  # it ends the whole run: the collection moved
        except Exception:
            logger.exception("Failed to enrich a group of %d chunks", len(ids))
    state = run.state
    failed = len(targets) - state["enriched_count"] - sum(state["skipped"].values())
    logger.info("Reindex ended: enriched %d of %d, skipped %s", state["enriched_count"], len(targets), state["skipped"])
    if failed:
        raise ReindexFailed(f"{failed} of {len(targets)} chunks could not be enriched.")
