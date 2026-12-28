# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Correct a transcript: reassign, split and join segments (#23667)."""

from fastapi import APIRouter, Depends, HTTPException, Request

from transcriber.corrections import (
    JOINED_TOO_LONG,
    MAX_SEGMENT_CHARS,
    SPLIT_NEEDS_WORDS,
    CorrectionError,
    join_segments,
    split_segment,
)
from transcriber.database import Database
from transcriber.deps import authenticate, get_transcriber_db_from_request
from transcriber.models import SegmentJoin, SegmentOut, SegmentSpeaker, SegmentSplit
from transcriber.routes.transcripts import _require_editable, _require_recording_owner, correction_refusals, present_row

router = APIRouter(tags=["transcriber-corrections"], dependencies=[Depends(authenticate)])


async def _owned_segments(segment_id: int, request: Request, db: Database) -> tuple[dict, list[dict]]:
    """The segment and the current transcript it belongs to, for its owner only."""
    segment = await db.get_segment(segment_id)
    if not segment:
        raise HTTPException(404, "Segment not found")
    await _require_recording_owner(segment["recording_id"], request, db)
    current = await db.list_segments(segment["recording_id"])
    await _require_editable(segment["recording_id"], db, segment)
    return segment, current


@router.patch("/segments/{segment_id}/speaker", response_model=SegmentOut)
async def reassign_segment(
    segment_id: int, body: SegmentSpeaker, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    segment, _ = await _owned_segments(segment_id, request, db)
    speakers = await db.list_speakers(segment["recording_id"])
    if not any(s["id"] == body.speaker_id for s in speakers):
        raise HTTPException(400, "That speaker does not belong to this recording")
    with correction_refusals():
        await db.set_segment_speaker(segment_id, body.speaker_id)
    return present_row(SegmentOut, await db.get_segment(segment_id))


@router.post("/segments/{segment_id}/split", response_model=list[SegmentOut])
async def split(
    segment_id: int, body: SegmentSplit, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    segment, _ = await _owned_segments(segment_id, request, db)
    if segment["text"] != body.expected_text:
        raise HTTPException(409, {"code": "changed", "message": "the segment changed since it was read"})
    try:
        first, second = split_segment(segment, body.position)
    except CorrectionError as exc:
        raise HTTPException(400, SPLIT_NEEDS_WORDS) from exc
    with correction_refusals():
        new_id = await db.apply_split(segment, first, second)
    return [present_row(SegmentOut, await db.get_segment(i)) for i in (segment_id, new_id)]


@router.post("/segments/join", response_model=SegmentOut)
async def join(body: SegmentJoin, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    segment, current = await _owned_segments(body.segment_ids[0], request, db)
    order = [s["id"] for s in current]
    if any(i not in order for i in body.segment_ids):
        other = await db.get_segment(body.segment_ids[1])
        if other and other["recording_id"] != segment["recording_id"]:
            raise HTTPException(400, "Both segments must belong to the same recording")
        raise HTTPException(409, {"code": "changed", "message": "the segment changed since it was read"})
    first, second = sorted((order.index(i) for i in body.segment_ids))
    if second - first != 1:
        raise HTTPException(400, "Only neighbouring segments can be joined")
    keep, merged = current[first], current[second]
    joined = join_segments(keep, merged)
    if len(joined["text"]) > MAX_SEGMENT_CHARS:
        raise HTTPException(400, JOINED_TOO_LONG)
    with correction_refusals():
        await db.apply_join(keep, merged, joined)
    return present_row(SegmentOut, await db.get_segment(keep["id"]))
