# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/kb.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""KB push and status routes."""

from fastapi import APIRouter, Depends, HTTPException, Request

from autobot_shared.logging_manager import get_logger
from transcriber.database import Database
from transcriber.deps import (
    authenticate,
    caller_can_access,
    caller_id_of,
    caller_is_admin,
    get_transcriber_db_from_request,
)
from transcriber.export.segments import build_segment_list, missing_transcript_detail
from transcriber.handover_run import KbAddRunning, KbStoredPartly, add_handed_over, handover_of
from transcriber.knowledge.kb_push import push_to_kb, route_to_collection
from transcriber.models import KbPushOutcome, KbPushRequest, KbPushStatus

logger = get_logger(__name__)
router = APIRouter(tags=["transcriber-kb"], dependencies=[Depends(authenticate)])


def _push_outcome(result: dict, collection_id: str) -> str:
    """Name the outcome from the counts, never from the fact that the call returned.

    A collection that was asked for and does not hold every one of them is
    reported too: the segments are in the Knowledge Base and retrievable, but the
    collection the caller named lacks some or all of them.
    """
    landed = result["indexed"] + result["duplicate"]
    if result["failed"] and not landed:
        return "failed"
    joined = result["collection"]["added"] + result["collection"]["already_present"]
    if result["failed"] or (collection_id and landed and (result["collection"]["missing"] or not joined)):
        return "partial"
    return "ok"


def _caller_principal(request: Request) -> dict:
    """Who a write made by this request is made as: the caller now, never who handed the recording over."""
    user = request.state.user
    user_id = getattr(user, "principal_id", None) or user.id
    return {"user_id": user_id, "org_id": getattr(user, "org_id", None) or None, "role": getattr(user, "role", None)}


async def _push_handed_over(db: Database, recording: dict, collection_id: str, caller: str, principal: dict) -> dict:
    """Add the entry a recording was handed over for; one already stored is not stored twice.

    The counts are of the facts the transcript is stored as; a long one is stored as several.
    """
    counts = {"segments": 1, "indexed": 0, "duplicate": 0, "failed": 0}
    collection = {"added": 0, "already_present": 0, "missing": 0}
    try:
        result = await add_handed_over(db, recording, collection_id, caller, principal=principal)
    except KbAddRunning:
        raise HTTPException(409, "The transcript is being added to the knowledge base now. Try again shortly.")
    except KbStoredPartly as exc:
        counts.update(segments=exc.total, indexed=exc.stored - exc.duplicate, duplicate=exc.duplicate)
        counts.update(failed=exc.total - exc.stored)
        return {"status": _push_outcome({**counts, "collection": collection}, ""), **counts, "collection": collection}
    except Exception:
        logger.error("Recording %s was not added to the knowledge base", recording["id"], exc_info=True)
        return {"status": "failed", **counts, "failed": 1, "collection": collection}
    if result is None:
        return {"status": "ok", **counts, "segments": 0, "collection": collection}
    from knowledge import get_knowledge_base  # the knowledge stack is not loaded to mount a route
    from knowledge.kb_ingest_result import reused_parts, stored_fact_ids

    fact_ids, reused = stored_fact_ids(result), len(reused_parts(result))
    counts.update(segments=len(fact_ids), indexed=len(fact_ids) - reused, duplicate=reused)
    collection = await route_to_collection(await get_knowledge_base(), collection_id, fact_ids)
    outcome = {**counts, "collection": collection}
    return {"status": _push_outcome(outcome, collection_id), **outcome}


@router.post("/recordings/{recording_id}/kb/push", response_model=KbPushOutcome)
async def kb_push(
    recording_id: int,
    body: KbPushRequest,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    if not rec["has_transcript"]:  # a failed later run leaves the earlier transcript shown
        raise HTTPException(400, missing_transcript_detail(rec))
    caller = caller_id_of(request)
    collection_id = body.collection_id or ""  # "" is how "no collection" is passed on and stored
    if collection_id and not caller_is_admin(request):  # collections have no owner: only admins manage them
        raise HTTPException(403, "Only an administrator may add to a collection")
    if "kb" in (handover_of(rec) or {}):  # its own entry, with its title, category and tags (#23731)
        return await _push_handed_over(db, rec, collection_id, caller, _caller_principal(request))
    segments = await build_segment_list(recording_id, db)
    result = await push_to_kb(
        recording_id=recording_id,
        recording_filename=rec["filename"],
        segments=segments,
        collection_id=collection_id,
        pushed_by=caller,
    )
    # A row here is what /kb/status reports as "pushed", so it is written only once
    # something actually reached the Knowledge Base. The previous
    # `result.get("indexed", len(segments))` reported every segment as indexed
    # whenever the push returned no count at all -- which, while push_to_kb called
    # a method that does not exist, was every push it could ever have made (#17022).
    landed = result["indexed"] + result["duplicate"]
    if landed:
        await db.create_kb_push(recording_id, collection_id, caller)
    return {
        "status": _push_outcome(result, collection_id),
        "segments": result["segments"],
        "indexed": result["indexed"],
        "duplicate": result["duplicate"],
        "failed": result["failed"],
        "collection": result["collection"],
    }


@router.get("/recordings/{recording_id}/kb/status", response_model=KbPushStatus)
async def kb_status(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    rec = await db.get_recording(recording_id)
    if not rec or not caller_can_access(rec, request):
        raise HTTPException(404, "Recording not found")
    push = await db.get_latest_kb_push(recording_id)
    if not push:
        return KbPushStatus(pushed=False, pushed_at=None, kb_collection_id=None, pushed_by=None)
    return KbPushStatus(
        pushed=True,
        pushed_at=push["pushed_at"],
        kb_collection_id=push["kb_collection_id"] or None,
        pushed_by=push["pushed_by"],
    )
