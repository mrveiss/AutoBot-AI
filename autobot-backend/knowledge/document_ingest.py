# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chunked, budgeted, resumable document ingest for ``add_document`` (#17830, #17986).

A document is split by ``autobot_shared.doc_chunking`` into chunks that are stored
as ordinary facts sharing a ``document_id``. Chunk 0 keeps the document id as its
fact id (so existing callers' ``fact_id`` stays addressable); later chunks use
``<doc_id>:chunk:<n>``. A per-document record in Redis carries the ingest status:

(``autobot_shared.status_enums.OperationOutcome``; also the result's ``status``)

* ``success``  -- every chunk stored
* ``partial``  -- the time budget ran out after at least one chunk was stored
* ``timeout``  -- the budget ran out with nothing stored

A retry with the same ``doc_id`` and the same content resumes after the last
stored chunk instead of restarting.

Every chunk is the document's own copy of its words, so another document that is corrected or deleted takes
nothing from this one (#24057). A document pushed without an id is compared as a whole: an identical one that was
stored that way is written again under its id, and each chunk then finds itself.
"""

import asyncio
import json
import time
import uuid
from typing import Any, Dict, List, NamedTuple

from autobot_shared.content_digest import content_digest
from autobot_shared.doc_chunking import chunk_plain_text
from autobot_shared.env_utils import env_int, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.status_enums import OperationOutcome
from knowledge.chunk_provenance import chunk_page_metadata, locate_chunks
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.judged_write import is_judged, judged_row
from knowledge.source_copies import OWN_COPY

logger = get_logger(__name__)

INGEST_RECORD_PREFIX = "kb:ingest:"
# Token budget per stored chunk (~4 chars/token) and how long a per-document ingest record is kept for resume.
KB_CHUNK_MAX_TOKENS = env_int_clamped("AUTOBOT_KB_CHUNK_MAX_TOKENS", 800, 50, 100000)
KB_INGEST_RECORD_TTL_SECONDS = env_int("AUTOBOT_KB_INGEST_RECORD_TTL_SECONDS", 30 * 24 * 3600)


def chunk_id_prefix(doc_id: str) -> str:
    """What the fact ids of the chunks of *doc_id* after the first begin with."""
    return "%s:chunk:" % doc_id


def chunk_fact_id(doc_id: str, index: int) -> str:
    """Deterministic fact id of chunk *index*; chunk 0 is the document id itself."""
    return doc_id if index == 0 else "%s%d" % (chunk_id_prefix(doc_id), index)


def _chunk_metadata(metadata: Dict[str, Any], doc_id: str, index: int, total: int, offsets) -> Dict[str, Any]:
    chunk_meta = chunk_page_metadata(metadata, offsets)
    chunk_meta.update({"document_id": doc_id, "chunk_index": index, "chunk_count": total})
    return chunk_meta


def _record_key(doc_id: str) -> str:
    return INGEST_RECORD_PREFIX + doc_id


async def read_ingest_record(kb, doc_id: str) -> Dict[str, str]:
    """Return the ingest record for *doc_id* (empty dict if none)."""
    raw = await asyncio.to_thread(kb.redis_client.hgetall, _record_key(doc_id))
    return {decode_redis_value(k): decode_redis_value(v) for k, v in (raw or {}).items()}


async def _earlier_version(kb, doc_id: str) -> Dict[str, str]:
    """The ingest record; once that has expired, only the number of chunks, from the stored document itself."""
    if record := await read_ingest_record(kb, doc_id):
        return record
    total = await kb.stored_chunk_count(doc_id)
    return {"chunks_total": str(total)} if total else {}


async def _write_record(
    kb, doc_id: str, status: OperationOutcome, stored: int, total: int, extra: Dict[str, Any]
) -> None:
    key = _record_key(doc_id)
    mapping = {"status": status.value, "chunks_stored": stored, "chunks_total": total, "updated_at": int(time.time())}
    mapping.update(extra)
    await asyncio.to_thread(kb.redis_client.hset, key, mapping=mapping)
    await asyncio.to_thread(kb.redis_client.expire, key, KB_INGEST_RECORD_TTL_SECONDS)


async def _drop_chunk(kb, fact_id: str) -> None:
    if is_judged(fact_id):  # a chunk that was replaced since stays, and the ingest says so
        result = await kb.delete_fact_if_unchanged(fact_id, judged_row(fact_id))
    else:
        result = await kb.delete_fact(fact_id)
    if result.get("unavailable") and await kb._read_fact_for_write(fact_id) is None:
        return  # no entry is stored under this id, so there is no chunk to drop
    if result.get("status") in ("error", "changed") and result.get("message") != FACT_NOT_FOUND:
        raise RuntimeError(f"could not drop replaced chunk {fact_id}: {result.get('message')}")


def _chunks_before(record: Dict[str, str]) -> int:
    """How many chunks earlier versions may still have, also when a later one stopped before it dropped them."""
    return max(int(record.get("chunks_total") or 0), int(record.get("chunks_before") or 0))


async def chunks_held(kb, doc_id: str) -> int:
    """How many chunk ids of *doc_id* a new version may write over or drop."""
    return _chunks_before(await _earlier_version(kb, doc_id))


def chunk_texts(content: str) -> List[str]:
    """The texts :func:`ingest_document` stores for *content*, one per chunk."""
    chunks = chunk_plain_text(content, KB_CHUNK_MAX_TOKENS)
    return [content] if len(chunks) == 1 else chunks


async def _drop_orphans(kb, doc_id: str, new_total: int, record: Dict[str, str]) -> None:
    """Delete this document's own chunks past the new count, once the shorter content that replaces them is stored.

    These are derived chunks of the same document id being replaced, not user data: left behind they
    would keep serving text the document no longer contains.
    """
    for index in range(max(new_total, 1), _chunks_before(record)):
        await _drop_chunk(kb, chunk_fact_id(doc_id, index))
    if new_total == 1 and record:
        await asyncio.to_thread(kb.redis_client.delete, _record_key(doc_id))


async def _store_chunk(kb, text: str, metadata: Dict[str, Any], fact_id: str, interrupted: bool) -> Dict[str, Any]:
    """Store one chunk. The one a prior attempt was interrupted on may have its row but no vector: it is then embedded
    again. It is not dropped first, or a second failure would lose it. Another text in it is replaced as always."""
    result = await _store_in_place(kb, text, metadata, fact_id)
    if interrupted and result.get("status") == "duplicate" and result.get("fact_id") == fact_id:
        await kb.serve_what_is_stored(fact_id)
    return result


async def _store_in_place(kb, text: str, metadata: Dict[str, Any], own_id: str) -> Dict[str, Any]:
    """Store *text* under *own_id*, which afterwards holds it or nothing (#23881)."""
    result = await kb._add_document_internal(text, metadata, own_id)
    await drop_replaced_by_duplicate(kb, own_id, result)
    return result


async def drop_replaced_by_duplicate(kb, own_id: str, result: Dict[str, Any]) -> None:
    """Drop what *own_id* held when its new text was found stored under another id: search would keep the old words."""
    if result.get("status") == "duplicate" and result.get("fact_id") not in (None, "?", own_id):
        await _drop_chunk(kb, own_id)


def _outcome(
    status: OperationOutcome, doc_id: str, total: int, first_id: str | None, fact_ids: List[str], reused: list
) -> Dict[str, Any]:
    """Build the caller-facing result; ``status`` is the OperationOutcome value.

    ``fact_ids`` names every stored chunk's fact: one found already stored keeps the id it had, not the one asked
    for. ``duplicate_chunks`` is ``(chunk index, fact id)`` for those this call found so.
    """
    stored = len(fact_ids)
    return {
        "fact_ids": fact_ids,
        "duplicate_chunks": reused,
        "status": status.value,
        "fact_id": (first_id or doc_id) if stored else None,
        "document_id": doc_id,
        "chunks_stored": stored,
        "chunks_total": total,
    }


async def _ingest_single(kb, text: str, metadata: Dict[str, Any], doc_id: str | None, budget: float) -> Dict[str, Any]:
    """A document within one chunk: stored as before, all-or-nothing."""
    record: Dict[str, str] = {}
    if doc_id and getattr(kb, "redis_client", None) is not None and (record := await _earlier_version(kb, doc_id)):
        # From here on the record's text is no longer what is stored, so nothing may be skipped because of it.
        await asyncio.to_thread(kb.redis_client.hset, _record_key(doc_id), mapping={**record, "content_digest": ""})
        await asyncio.to_thread(kb.redis_client.expire, _record_key(doc_id), KB_INGEST_RECORD_TTL_SECONDS)
    doc_id = doc_id or str(uuid.uuid4())
    try:
        result = await asyncio.wait_for(_store_in_place(kb, text, metadata, doc_id), timeout=budget)
    except asyncio.TimeoutError:
        logger.warning("Document addition timed out")
        return {"status": "timeout", "message": "Document addition timed out"}
    if record and result.get("status") in ("success", "duplicate"):
        await _drop_orphans(kb, doc_id, 1, record)
    return result


async def _chunks_to_skip(kb, doc_id: str, record: Dict[str, str], stored: int) -> List[str]:
    """The fact ids of the first *stored* chunks when they are this document's own and all still there, else none.

    The record outlives a deleted document, and one from before #24057 can name the facts of another document.
    """
    own = [chunk_fact_id(doc_id, index) for index in range(stored)]
    if json.loads(record.get("fact_ids") or "[]")[:stored] != own:
        return []
    there = await asyncio.to_thread(lambda: all(kb.redis_client.exists("fact:%s" % fact_id) for fact_id in own))
    return own if there else []


class _Start(NamedTuple):
    """Where an ingest begins."""

    doc_id: str
    fact_ids: List[str] = []  # of the chunks to skip
    interrupted_at: int | None = None  # the chunk a prior attempt may have stopped on
    first_id: str | None = None
    chunks_before: int = 0
    recorded: bool = True  # False when this only finds the chunks of a finished document, whose record stays as it is


def _same_text(record, digest) -> bool:
    return record.get("content_digest") == digest


async def _plan(kb, doc_id: str, digest: str, *, skip: bool = True) -> _Start:
    """Where to go on with *doc_id*. When nothing can be skipped, each chunk answers for itself."""
    record = await _earlier_version(kb, doc_id)
    before = _chunks_before(record)
    if not _same_text(record, digest):
        return _Start(doc_id, chunks_before=before)
    stored = int(record.get("chunks_stored", 0))
    fact_ids = await _chunks_to_skip(kb, doc_id, record, stored) if skip else []
    # Not the record's first id: one from before #24057 can name the fact of another document.
    return _Start(doc_id, fact_ids, stored, fact_ids[0] if fact_ids else None, before)


async def _start(kb, chunks: List[str], metadata: Dict[str, Any], doc_id: str | None, digest: str) -> _Start:
    if doc_id:
        return await _plan(kb, doc_id, digest)
    identical = await _identical_document(kb, chunks, metadata, digest)
    if identical is None:
        return _Start(str(uuid.uuid4()))
    found, unfinished = identical  # each stored chunk then finds itself, and the rest is added
    return await _plan(kb, found, digest, skip=False) if unfinished else _Start(found, recorded=False)


async def stopped_part_way(kb, doc_id: str, digest: str) -> bool:
    """Whether the last ingest of *doc_id* was of the text with *digest* and did not store all of it."""
    record = await read_ingest_record(kb, doc_id)
    return _same_text(record, digest) and record.get("status") != OperationOutcome.SUCCESS.value


async def _identical_document(kb, chunks: List[str], metadata: Dict[str, Any], digest: str) -> tuple[str, bool] | None:
    try:
        return await kb.identical_document(chunks, metadata, digest)
    except Exception as exc:  # then it is stored a second time, which loses nothing
        logger.warning("Could not look for an identical document: %s", type(exc).__name__)
        return None


async def _is_named(kb, doc_id: str, digest: str) -> bool:
    """False for the rest of a document that was pushed without an id and got this one for the retry."""
    record = await read_ingest_record(kb, doc_id)
    return not (record.get("unnamed") and _same_text(record, digest))


async def ingest_document(
    kb, content: str, metadata: Dict[str, Any], doc_id: str | None, budget: float
) -> Dict[str, Any]:
    """Chunk *content* and store it within *budget* seconds, keeping what was stored on timeout."""
    chunks: List[str] = chunk_plain_text(content, KB_CHUNK_MAX_TOKENS)
    total = len(chunks)
    if total == 1:
        marked = {**metadata, OWN_COPY: True} if doc_id else metadata
        return await _ingest_single(kb, content, marked, doc_id, budget)
    digest = content_digest(content)
    named = bool(doc_id) and await _is_named(kb, doc_id, digest)
    if named:
        metadata = {**metadata, OWN_COPY: True}
    return await _ingest_chunks(kb, content, chunks, metadata, doc_id, digest, named, budget)


async def _ingest_chunks(
    kb, content: str, chunks: List[str], metadata: Dict[str, Any], doc_id: str | None, digest: str, named, budget: float
) -> Dict[str, Any]:
    total = len(chunks)
    start = await _start(kb, chunks, metadata, doc_id, digest)
    doc_id, first_id, fact_ids = start.doc_id, start.first_id, list(start.fact_ids)
    stored = len(fact_ids)

    async def record(outcome: OperationOutcome, **more) -> None:
        if start.recorded:
            extra = {**_extra(digest, first_id, fact_ids, named), **more}
            await _write_record(kb, doc_id, outcome, stored, total, extra)

    # Before the first write, so that a run that is cut off never leaves the record of a text no longer stored.
    await record(OperationOutcome.PARTIAL, chunks_before=start.chunks_before)
    offsets = locate_chunks(content, chunks) if "page_spans" in metadata else [None] * total
    deadline = time.monotonic() + budget
    status, reused, unfound = OperationOutcome.SUCCESS, [], {}
    for index in range(stored, total):
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError
            chunk_meta = _chunk_metadata(metadata, doc_id, index, total, offsets[index])
            interrupted = index == start.interrupted_at
            res = await asyncio.wait_for(
                _store_chunk(kb, chunks[index], chunk_meta, chunk_fact_id(doc_id, index), interrupted),
                timeout=remaining,
            )
        except asyncio.TimeoutError:
            logger.warning("Document %s ingest budget exhausted at chunk %d/%d", doc_id, index, total)
            status = OperationOutcome.PARTIAL if stored else OperationOutcome.TIMEOUT
            break
        if res.get("status") not in ("success", "duplicate"):
            if not stored:
                return res
            status = OperationOutcome.PARTIAL
            break
        fact_id = res.get("fact_id") or chunk_fact_id(doc_id, index)
        first_id = first_id or fact_id
        fact_ids.append(fact_id)
        if res.get("status") == "duplicate":
            reused.append((index, fact_id))
        unfound.update({"search_stale": True} if res.get("search_stale") else {})  # a chunk without its vector
        stored = index + 1
        await record(OperationOutcome.PARTIAL)
    if status is OperationOutcome.SUCCESS:
        await _drop_orphans(kb, doc_id, total, {"chunks_total": str(start.chunks_before)})
        await record(status, chunks_before=0)
    else:
        await record(status)
    return {**_outcome(status, doc_id, total, first_id, fact_ids, reused), **unfound}


def _extra(digest: str, first_id: str | None, fact_ids: List[str], named: bool) -> Dict[str, Any]:
    return {
        "content_digest": digest,
        "first_fact_id": first_id or "",
        "fact_ids": json.dumps(fact_ids),
        "unnamed": "" if named else "1",
    }
