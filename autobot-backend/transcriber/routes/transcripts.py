# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/routes/transcripts.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcript routes: segments, speakers, notes."""

import contextlib
import time
from typing import Iterator, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from autobot_shared.logging_manager import get_logger
from transcriber.database import Database
from transcriber.db_runs import run_is_live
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

logger = get_logger(__name__)
router = APIRouter(tags=["transcriber-transcripts"], dependencies=[Depends(authenticate)])


_Answer = TypeVar("_Answer", bound=BaseModel)


def present_row(model: type[_Answer], row: dict | None) -> _Answer:
    """*row* as the answer; 404 when another request removed it after this one wrote or found it."""
    if row is None:
        raise HTTPException(404, "This was removed by another request")
    return model(**row)


async def present_recording(recording_id: int, db: Database) -> dict:
    recording = await db.get_recording(recording_id)
    if not recording:
        raise HTTPException(404, "Recording not found")
    return recording


async def _require_recording_owner(recording_id: int, request: Request, db: Database) -> None:
    """Raise 403 unless the caller may access the project containing this recording.

    Goes through can_access_transcriber_row like every other transcriber check -- this helper
    used to compare owners itself, which forked the policy (#9863, #15758).
    """
    recording = await present_recording(recording_id, db)
    project = await db.get_project(recording["project_id"])
    if not project or not caller_can_access(project, request):
        raise HTTPException(403, "Not authorized")


_CHANGED = "The transcript changed since it was read."
#: What the user is told for a ``StaleTranscript.code``; the store's own words go to the log (#17601).
_REFUSALS = {
    "already_named": "This speaker has already been named.",
    "name_taken": "This project already has a speaker with this name. Link to that speaker instead.",
    "already_running": "This recording is being processed.",
    "old_version": "This belongs to an earlier transcript.",
}


@contextlib.contextmanager
def correction_refusals() -> Iterator[None]:
    """A correction the store refuses, as the answer to its request: 409 with the reason, 404 for a row that is gone."""
    try:
        yield
    except StaleTranscript as exc:
        logger.info("Correction refused (%s): %s", exc.code, exc)
        raise HTTPException(409, {"code": exc.code, "message": _REFUSALS.get(exc.code, _CHANGED)}) from exc
    except KeyError as exc:
        logger.info("Correction of a row that is gone: %s", exc)
        raise HTTPException(404, "This part of the transcript no longer exists.") from exc


async def _require_editable(recording_id: int, db: Database, *rows: dict) -> None:
    """409 while a run is queued or under way, or when a row belongs to a version that is not shown.

    An early answer only: the store asks again in the transaction that writes.
    """
    recording = await present_recording(recording_id, db)
    if run_is_live(recording, time.time()):
        raise HTTPException(409, {"code": "already_running", "message": "This recording is being processed."})
    if any(row["version"] != recording["transcript_version"] for row in rows):
        raise HTTPException(409, {"code": "old_version", "message": "This belongs to an earlier transcript."})


@router.get("/recordings/{recording_id}/transcript", response_model=TranscriptOut)
async def get_transcript(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    await _require_recording_owner(recording_id, request, db)
    rec = await present_recording(recording_id, db)
    speakers, segments, _ = await db.read_transcript(recording_id)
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
    with correction_refusals():
        await db.update_segment_text(segment_id, body.text, expected_text=body.expected_text)
    return present_row(SegmentOut, await db.get_segment(segment_id))


@router.patch("/speakers/{speaker_id}", response_model=SpeakerOut)
async def update_speaker(
    speaker_id: int, body: SpeakerUpdate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    speaker = await db.get_speaker(speaker_id)
    if not speaker:
        raise HTTPException(404, "Speaker not found")
    await _require_recording_owner(speaker["recording_id"], request, db)
    await _require_editable(speaker["recording_id"], db, speaker)
    with correction_refusals():
        await db.name_speaker(speaker_id, body.display_name)
    return present_row(SpeakerOut, await db.get_speaker(speaker_id))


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
        with correction_refusals():
            await db.merge_speakers(body.source_speaker_id, body.target_speaker_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"success": True, "message": f"Speaker {body.source_speaker_id} merged into {body.target_speaker_id}"}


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
    with correction_refusals():
        nid = await db.create_note(segment_id, recording_id, body.content)
    return present_row(NoteOut, await db.get_note(nid))


@router.patch("/notes/{note_id}", response_model=NoteOut)
async def update_note(
    note_id: int, body: NoteUpdate, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    note = await db.get_note(note_id)
    if not note:
        raise HTTPException(404, "Note not found")
    await _require_recording_owner(note["recording_id"], request, db)
    await _require_editable(note["recording_id"], db)  # the store checks the note's own segment as it writes
    with correction_refusals():
        await db.update_note(note_id, body.content)
    return present_row(NoteOut, await db.get_note(note_id))


@router.delete("/notes/{note_id}", status_code=204)
async def delete_note(note_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    note = await db.get_note(note_id)
    if not note:
        raise HTTPException(404, "Note not found")
    await _require_recording_owner(note["recording_id"], request, db)
    await _require_editable(note["recording_id"], db)  # the store checks the note's own segment as it writes
    with correction_refusals():
        await db.delete_note(note_id)
    return Response(status_code=204)
