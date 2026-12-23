# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hand a recording to the worker, and say so on the recording when that fails (#23666)."""

import time

from autobot_shared.logging_manager import get_logger
from transcriber.database import Database
from transcriber.models import RecordingStatus

logger = get_logger(__name__)

QUEUE_FAILURE_STAGE = "QueueUnavailable"


async def enqueue_transcription(db: Database, recording_id: int) -> bool:
    """True when the task was queued; False leaves the recording in error, ready to run again."""
    try:
        from tasks.transcriber_tasks import transcribe_recording

        transcribe_recording.delay(recording_id)
    except Exception as exc:
        logger.warning("Could not queue recording_id=%s: %s", recording_id, type(exc).__name__)
        await db.update_recording_status(
            recording_id,
            RecordingStatus.ERROR.value,
            failure_stage=QUEUE_FAILURE_STAGE,
            failure_reason="The task queue is unavailable; run the recording again once it is back.",
        )
        return False
    logger.info("Transcription task enqueued for recording_id=%s", recording_id)
    await db.update_recording_fields(recording_id, run_requested_at=time.time())
    return True
