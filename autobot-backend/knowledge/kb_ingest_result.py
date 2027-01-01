# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``kb.add_document`` actually did, reported honestly to the caller (#17530)."""

from collections import Counter
from typing import Awaitable, TypeVar

from autobot_shared.logging_manager import get_logger
from knowledge.document_ingest import chunk_fact_id
from knowledge.ingestion_visibility import stamp_if_document
from knowledge.upload_rejections import UploadRejection, UploadRejectionCode

logger = get_logger(__name__)

_Stored = TypeVar("_Stored")


async def ingest_in_kb(kb, content: str, metadata: dict, **resume: str) -> dict:
    """Store *content* under *metadata* through the one ingest path (#18407) and return its result.

    An admin file upload, the only caller writing ``type: file``, is a document: SYSTEM unless something
    already claims it (#16693). ``success``, ``duplicate`` and ``partial`` come back; an ``error``, a
    ``timeout`` or any other status with nothing stored is rejected rather than reported as stored.
    ``doc_id`` of a ``partial`` one continues after its last stored chunk.
    """
    if metadata.get("type") == "file":
        stamp_if_document(metadata)
    result = await kb.add_document(content, metadata, **resume)
    status = result.get("status")
    if status == "timeout":
        raise UploadRejection(
            UploadRejectionCode.INGEST_TIMEOUT, "Storing the document timed out; nothing was saved.", status_code=504
        )
    if status not in ("success", "duplicate", "partial") or not result.get("fact_id"):
        logger.warning("Document ingest failed: status=%r message=%r", status, result.get("message"))
        raise UploadRejection(
            UploadRejectionCode.INGEST_FAILED, "The document could not be stored; nothing was saved.", status_code=500
        )
    if status == "partial":
        logger.warning(
            "Partial ingest: %s of %s chunks stored", result.get("chunks_stored"), result.get("chunks_total")
        )
    return result


async def ingest_whole_in_kb(kb, content: str, metadata: dict) -> dict:
    """:func:`ingest_in_kb` for a caller that reports only success: all of *content* is stored, or it is refused.

    One budget may not be enough for a long text, so a ``partial`` ingest goes on for as long as it advances (#24013).
    The refusal of one that stops advancing holds the last ``partial`` result, for a caller that reports it (#24026).
    """
    result = await ingest_in_kb(kb, content, metadata)
    while result.get("status") == "partial":
        stored = result.get("chunks_stored") or 0
        doc_id = result.get("document_id") or result["fact_id"]
        try:
            later = await ingest_in_kb(kb, content, metadata, doc_id=doc_id)
        except UploadRejection as exc:  # its "nothing was saved" is not true here: the earlier parts are
            raise _incomplete(doc_id, result) from exc
        if later.get("status") == "partial" and (later.get("chunks_stored") or 0) <= stored:
            raise _incomplete(doc_id, result)
        result = _with_earlier_reuse(result, later)
    return result


def _with_earlier_reuse(earlier: dict, later: dict) -> dict:
    """*later* naming as already there what either round found so (#24012, #24026).

    Below where *earlier* got, or under its own id where it stopped, a part *later* finds is this request's own.
    A document that was whole before this request (``already_whole``) has no new part: a later round skips them
    unchecked, so each of them counts as already there.
    """
    if earlier.get("already_whole"):
        return {**later, "duplicate_chunks": list(enumerate(stored_fact_ids(later)))}
    reached, doc_id = earlier.get("chunks_stored") or 0, later.get("document_id")
    found = [
        (index, fact_id)
        for index, fact_id in reused_parts(later)
        if index > reached or (index == reached and fact_id != chunk_fact_id(doc_id, index))
    ]
    return {**later, "duplicate_chunks": [*reused_parts(earlier), *found]}


async def stored_or_refused(storing: Awaitable[_Stored]) -> tuple[_Stored | str, UploadRejection | None]:
    """What *storing* answers; or, when only a part of the text is stored, its fact id and the refusal, to audit."""
    try:
        return await storing, None
    except UploadRejection as refused:
        if refused.detail_code != UploadRejectionCode.INGEST_INCOMPLETE.value:
            raise  # nothing is stored
        return refused.stored_as, refused


async def ingest_upload(kb, content: str, metadata: dict, whole: bool) -> tuple[dict, UploadRejection | None]:
    """Store an uploaded document. With *whole* a part of it is refused, for the caller to raise once it is audited.

    That is for a caller that reports only success and keeps the file otherwise: sent again, it goes on with the part.
    """
    if not whole:
        return await ingest_in_kb(kb, content, metadata), None
    stored, refused = await stored_or_refused(ingest_whole_in_kb(kb, content, metadata))
    return ({"status": "partial", "fact_id": stored}, refused) if refused else (stored, None)


def _incomplete(doc_id: str, last: dict) -> UploadRejection:
    stored, total = last.get("chunks_stored") or 0, last.get("chunks_total")
    refused = UploadRejection(
        UploadRejectionCode.INGEST_INCOMPLETE,
        f"Only {stored} of {total} parts could be stored.",
        status_code=500,
        stored=stored,
        total=total,
    )
    refused.stored_as, refused.partial = doc_id, last
    return refused


def stored_fact_ids(result: dict) -> list[str]:
    """The fact of every stored part of a document; one that was not split has one."""
    return result.get("fact_ids") or ([result["fact_id"]] if result.get("fact_id") else [])


def reused_parts(result: dict) -> list:
    """``(chunk index, fact id)`` of the parts answered with a fact that was already there."""
    if parts := result.get("duplicate_chunks"):
        return list(parts)
    return [(0, result["fact_id"])] if result.get("status") == "duplicate" else []


def _known_before(result: dict) -> int:
    """How many stored parts were there before; a part that repeats one this request stored is not (#24026)."""
    earlier = Counter(fact_id for _, fact_id in reused_parts(result))
    stored = Counter(stored_fact_ids(result))
    return sum(count for fact_id, count in earlier.items() if stored[fact_id] <= count)


def stored_fields(result: dict, message: str) -> dict:
    """Response fields saying how much of an entry is stored, and how much of that was there before (#24012, #24026).

    *message* is the route's own for an entry that is all new. One stored in part is never called added, nor is one
    that was there already: a long text answers ``success`` also when every part of it was. An entry that was not
    split is one part. A request that ran out of time knows only the parts it reached, hence "at least".
    """
    stored = result.get("chunks_stored", len(stored_fact_ids(result)))
    total, reused = result.get("chunks_total", stored), _known_before(result)
    status = "success"
    if result.get("status") == "partial":
        status = "partial"
        message = f"At least {stored} of {total} parts are stored; add the same content again to store the rest."
        if reused == stored:
            message = f"Nothing new was stored. {message}"
    elif reused and reused == stored:
        status = "duplicate"
        message = "This content, or nearly the same, is already stored; the entry keeps the access it has."
    elif reused:
        message = f"{reused} of {total} parts were already stored and keep the access they have."
    return {
        "status": status,
        "chunks_total": total,
        "chunks_stored": stored,
        "reused_parts": reused,
        "message": message,
    }
