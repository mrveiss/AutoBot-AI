# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/transcripts.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcript routes: segments, speakers, notes."""

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from autobot_shared.env_registry import env
from transcriber.database import Database
from transcriber.db_runs import run_abandoned
from transcriber.db_schema import StaleTranscript
from transcriber.deps import authenticate, caller_can_access, get_transcriber_db_from_request
from transcriber.models import (
    NoteCreate,
    NoteOut,
    NoteUpdate,
    RecordingOut,
    SegmentOut,
    SegmentUpdate,
    SpeakerMerge,
    SpeakerOut,
    SpeakerUpdate,
    TranscriptOut,
)
from transcriber.video_probe import with_video_probed

router = APIRouter(tags=["transcriber-transcripts"], dependencies=[Depends(authenticate)])


async def _require_recording_owner(recording_id: int, request: Request, db: Database) -> None:
    """Raise 403 unless the caller may access the project containing this recording.

    Goes through can_access_transcriber_row like every other transcriber check -- this helper
    used to compare owners itself, which forked the policy (#9863, #15758).
    """
    recording = await db.get_recording(recording_id)
    if not recording:
        raise HTTPException(404, "Recording not found")
    project = await db.get_project(recording["project_id"])
    if not project or not caller_can_access(project, request):
        raise HTTPException(403, "Not authorized")


def _run_is_live(recording: dict, now: float) -> bool:
    """True while a run is queued, however long the queue, or under way with a fresh heartbeat.

    A queued run will replace what is shown, so an edit made meanwhile would drop out of sight. One the queue
    lost can be cancelled or asked for again; a run whose worker died blocks nothing.
    """
    if recording["status"] == "processing":
        return not run_abandoned(recording, now, env("AUTOBOT_TRANSCRIBER_STALE_AFTER_SECONDS"))
    return recording["status"] == "pending" and bool(recording["run_requested_at"])


async def _require_editable(recording_id: int, db: Database, *rows: dict) -> None:
    """409 while a run is queued or under way, or when a row belongs to a version that is not shown."""
    recording = await db.get_recording(recording_id)
    if _run_is_live(recording, time.time()):
        raise HTTPException(409, {"code": "already_running", "message": "This recording is being processed."})
    if any(row["version"] != recording["transcript_version"] for row in rows):
        raise HTTPException(409, {"code": "old_version", "message": "This belongs to an earlier transcript."})


@router.get("/recordings/{recording_id}/transcript", response_model=TranscriptOut)
async def get_transcript(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    await _require_recording_owner(recording_id, request, db)
    rec = await db.get_recording(recording_id)
    speakers = await db.list_speakers(recording_id)
    segments = await db.list_segments(recording_id)
    return TranscriptOut(
        recording=RecordingOut(**await with_video_probed(db, rec)),
        speakers=[SpeakerOut(**s) for s in speakers],
        segments=[SegmentOut(**s) for s in segments],
    )


@router.patch("/segments/{segment_id}", response_model=SegmentOut)
async def update_segment(
    segment_id: int, body: SegmentUpdate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    segment = await db.get_segment(segment_id)
    if not segment:
        raise HTTPException(404, "Segment not found")
    await _require_recording_owner(segment["recording_id"], request, db)
    await _require_editable(segment["recording_id"], db, segment)
    try:
        await db.update_segment_text(segment_id, body.text, expected_text=body.expected_text)
    except StaleTranscript as e:
        raise HTTPException(409, {"code": "changed", "message": str(e)})
    updated = await db.get_segment(segment_id)
    return SegmentOut(**updated)


@router.patch("/speakers/{speaker_id}", response_model=SpeakerOut)
async def update_speaker(
    speaker_id: int, body: SpeakerUpdate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    speaker = await db.get_speaker(speaker_id)
    if not speaker:
        raise HTTPException(404, "Speaker not found")
    await _require_recording_owner(speaker["recording_id"], request, db)
    await _require_editable(speaker["recording_id"], db, speaker)
    await db.name_speaker(speaker_id, body.display_name)
    updated = await db.get_speaker(speaker_id)
    return SpeakerOut(**updated)


@router.post("/speakers/merge", status_code=200)
async def merge_speakers(body: SpeakerMerge, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    """Merge source speaker into target speaker.

    All segments from source will be reassigned to target, then source is deleted.
    """
    source = await db.get_speaker(body.source_speaker_id)
    if not source:
        raise HTTPException(404, f"no speaker with id={body.source_speaker_id}")
    await _require_recording_owner(source["recording_id"], request, db)
    await _require_editable(source["recording_id"], db, source)
    try:
        await db.merge_speakers(body.source_speaker_id, body.target_speaker_id)
        return {"success": True, "message": f"Speaker {body.source_speaker_id} merged into {body.target_speaker_id}"}
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except StaleTranscript as e:
        raise HTTPException(409, {"code": "old_version", "message": str(e)})


@router.post("/segments/{segment_id}/notes", response_model=NoteOut, status_code=201)
async def create_note(
    segment_id: int, body: NoteCreate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    segment = await db.get_segment(segment_id)
    if not segment:
        raise HTTPException(404, "Segment not found")
    recording_id = segment["recording_id"]
    await _require_recording_owner(recording_id, request, db)
    await _require_editable(recording_id, db, segment)
    nid = await db.create_note(segment_id, recording_id, body.content)
    note = await db.get_note(nid)
    return NoteOut(**note)


@router.patch("/notes/{note_id}", response_model=NoteOut)
async def update_note(
    note_id: int, body: NoteUpdate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    note = await db.get_note(note_id)
    if not note:
        raise HTTPException(404, "Note not found")
    await _require_recording_owner(note["recording_id"], request, db)
    await _require_editable(note["recording_id"], db, await db.get_segment(note["segment_id"]))
    await db.update_note(note_id, body.content)
    return NoteOut(**await db.get_note(note_id))


@router.delete("/notes/{note_id}", status_code=204)
async def delete_note(note_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    note = await db.get_note(note_id)
    if not note:
        raise HTTPException(404, "Note not found")
    await _require_recording_owner(note["recording_id"], request, db)
    await _require_editable(note["recording_id"], db, await db.get_segment(note["segment_id"]))
    await db.delete_note(note_id)
    return Response(status_code=204)
