# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Run a recording again, and return to an earlier transcript (#23666)."""

import time

from fastapi import APIRouter, Depends, HTTPException, Request

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from transcriber.database import Database
from transcriber.db_runs import UnconfirmedCorrections
from transcriber.deps import authenticate, caller_can_access, get_transcriber_db_from_request
from transcriber.models import RecordingOut, RerunRequest, TranscriptVersionOut
from transcriber.routes.transcripts import present_row

logger = get_logger(__name__)
router = APIRouter(tags=["transcriber-runs"], dependencies=[Depends(authenticate)])


QUEUE_FAILURE_STAGE = "QueueUnavailable"


async def enqueue_transcription(db: Database, recording_id: int, run_id: int) -> bool:
    """True when the task was queued; False leaves the recording in error, ready to run again.

    Only queued run *run_id* is written to: a slow broker may answer after that run was replaced.
    """
    try:
        from tasks.transcriber_tasks import transcribe_recording

        transcribe_recording.delay(recording_id)
    except Exception as exc:
        logger.warning("Could not queue recording_id=%s: %s", recording_id, type(exc).__name__)
        reason = "The task queue is unavailable; run the recording again once it is back."
        await db.fail_unsent_run(recording_id, run_id, QUEUE_FAILURE_STAGE, reason)
        return False
    logger.info("Transcription task enqueued for recording_id=%s", recording_id)
    await db.note_run_sent(recording_id, run_id, time.time())
    return True


async def _owned_recording(recording_id: int, request: Request, db: Database) -> dict:
    recording = await db.get_recording(recording_id)
    if not recording or not caller_can_access(recording, request):
        raise HTTPException(404, "Recording not found")
    return recording


def _busy() -> HTTPException:
    return HTTPException(409, {"code": "already_running", "message": "This recording is already being processed."})


@router.post("/recordings/{recording_id}/rerun", response_model=RecordingOut, status_code=202)
async def rerun_recording(
    recording_id: int,
    body: RerunRequest,
    request: Request,
    db: Database = Depends(get_transcriber_db_from_request),
):
    await _owned_recording(recording_id, request, db)
    await db.keep_current_version(recording_id)
    try:
        run_id = await db.queue_run(
            recording_id,
            now=time.time(),
            stale_after=env("AUTOBOT_TRANSCRIBER_STALE_AFTER_SECONDS"),
            stuck_after=env("AUTOBOT_TRANSCRIBER_PENDING_STUCK_SECONDS"),
            expected_speakers=body.expected_speakers,
            language=body.language,
            confirmed=body.confirm,
        )
    except UnconfirmedCorrections as exc:
        raise HTTPException(409, {"code": "confirm_corrections", **exc.counts}) from exc
    if run_id is None:
        raise _busy()
    await enqueue_transcription(db, recording_id, run_id)
    return present_row(RecordingOut, await db.get_recording(recording_id))


@router.post("/recordings/{recording_id}/cancel-queued", response_model=RecordingOut)
async def cancel_queued_run(
    recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    """Take back a run that is still queued, or that the queue lost: the recording can be edited again."""
    await _owned_recording(recording_id, request, db)
    if not await db.cancel_queued_run(recording_id):
        raise HTTPException(409, {"code": "not_queued", "message": "No run of this recording is waiting."})
    return present_row(RecordingOut, await db.get_recording(recording_id))


@router.get("/recordings/{recording_id}/versions", response_model=list[TranscriptVersionOut])
async def list_versions(recording_id: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)):
    await _owned_recording(recording_id, request, db)
    return [TranscriptVersionOut(**v) for v in await db.list_versions(recording_id)]


@router.post("/recordings/{recording_id}/versions/{version}/restore", response_model=RecordingOut)
async def restore_version(
    recording_id: int, version: int, request: Request, db: Database = Depends(get_transcriber_db_from_request)
):
    await _owned_recording(recording_id, request, db)
    await db.keep_current_version(recording_id)
    stale_after = env("AUTOBOT_TRANSCRIBER_STALE_AFTER_SECONDS")
    if not await db.restore_version(recording_id, version, now=time.time(), stale_after=stale_after):
        if not any(v["version"] == version for v in await db.list_versions(recording_id)):
            raise HTTPException(404, "Version not found")
        raise _busy()
    return present_row(RecordingOut, await db.get_recording(recording_id))
