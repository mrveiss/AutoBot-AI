# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``kb.add_document`` actually did, reported honestly to the caller (#17530)."""

from collections import Counter

from autobot_shared.logging_manager import get_logger
from knowledge.ingestion_visibility import stamp_if_document
from knowledge.upload_rejections import UploadRejection, UploadRejectionCode

logger = get_logger(__name__)


async def ingest_in_kb(kb, content: str, metadata: dict) -> dict:
    """Store *content* under *metadata* through the one ingest path (#18407) and return its result.

    An admin file upload, the only caller writing ``type: file``, is a document: SYSTEM unless something
    already claims it (#16693). ``success``, ``duplicate`` and ``partial`` come back; an ``error``, a
    ``timeout`` or any other status with nothing stored is rejected rather than reported as stored.
    """
    if metadata.get("type") == "file":
        stamp_if_document(metadata)
    result = await kb.add_document(content, metadata)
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
