# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Transcriber Celery Tasks (GH#10128)

Async Celery task that drives the transcription pipeline for each uploaded
recording.  The task body is synchronous (Celery requirement); all async
work runs on the worker loop via ``run_in_worker_loop`` (#20887), like
``tasks/mobile_device_tasks.py``.
"""

import os
import threading

from autobot_shared.logging_manager import get_logger
from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app

logger = get_logger(__name__)

_RECYCLE_DELAY_SECONDS = 5.0


@celery_app.task(
    name="tasks.transcribe_recording",
    acks_late=True,
    max_retries=3,
)
def transcribe_recording(recording_id: int) -> dict:
    """Enqueue-and-forget task: run the transcription pipeline for *recording_id*.

    Args:
        recording_id: Primary key of the recording row to process.

    Returns:
        Dict returned by ``TranscriberOrchestrator.process_recording``.
    """
    logger.info("Celery: transcribe_recording started for recording_id=%d", recording_id)
    try:
        result = run_in_worker_loop(_run_pipeline(recording_id))
    finally:
        _recycle_if_engine_hung()
    logger.info("Celery: transcribe_recording done for recording_id=%d", recording_id)
    return result


def _recycle_if_engine_hung() -> None:
    """Replace this worker process when its speech engine hung; the pool starts a fresh one (#23121)."""
    from media.audio.pipeline import whisper_engine_hung

    if whisper_engine_hung():
        logger.error("Speech engine hung: this worker process exits so that a new one takes its place")
        # Delayed so the task's own outcome is sent first; os._exit because the stuck thread never joins.
        threading.Timer(_RECYCLE_DELAY_SECONDS, os._exit, (os.EX_SOFTWARE,)).start()


async def _run_pipeline(recording_id: int) -> dict:
    """Async wrapper so the orchestrator can use await internally."""
    from transcriber.orchestrator import get_transcriber_orchestrator

    orchestrator = get_transcriber_orchestrator()
    return await orchestrator.process_recording(recording_id)
