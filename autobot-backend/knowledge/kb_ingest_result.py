# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``kb.add_document`` actually did, reported honestly to the caller (#17530)."""

from typing import Awaitable, TypeVar

from autobot_shared.logging_manager import get_logger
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
    """
    result = await ingest_in_kb(kb, content, metadata)
    while result.get("status") == "partial":
        stored, total = result.get("chunks_stored") or 0, result.get("chunks_total")
        doc_id = result.get("document_id") or result["fact_id"]
        try:
            result = await ingest_in_kb(kb, content, metadata, doc_id=doc_id)
        except UploadRejection as exc:  # its "nothing was saved" is not true here: the earlier parts are
            raise _incomplete(doc_id, stored, total) from exc
        if result.get("status") == "partial" and (result.get("chunks_stored") or 0) <= stored:
            raise _incomplete(doc_id, stored, total)
    return result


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


def _incomplete(doc_id: str, stored: int, total: int | None) -> UploadRejection:
    refused = UploadRejection(
        UploadRejectionCode.INGEST_INCOMPLETE,
        f"Only {stored} of {total} parts could be stored.",
        status_code=500,
        stored=stored,
        total=total,
    )
    refused.stored_as = doc_id
    return refused


def stored_fact_ids(result: dict) -> list[str]:
    """The fact of every stored part of a document; one that was not split has one."""
    return result.get("fact_ids") or ([result["fact_id"]] if result.get("fact_id") else [])


def reused_parts(result: dict) -> list:
    """``(chunk index, fact id)`` of the parts answered with a fact that was already there."""
    if parts := result.get("duplicate_chunks"):
        return list(parts)
    return [(0, result["fact_id"])] if result.get("status") == "duplicate" else []


def partial_note(result: dict) -> dict:
    """Response fields saying how much of a ``partial`` ingest was stored; empty for a complete one."""
    if result.get("status") != "partial":
        return {}
    stored, total = result.get("chunks_stored"), result.get("chunks_total")
    return {
        "status": "partial",
        "chunks_stored": stored,
        "chunks_total": total,
        "message": f"Only {stored} of {total} chunks were stored before the ingest budget ran out; upload to resume.",
    }
