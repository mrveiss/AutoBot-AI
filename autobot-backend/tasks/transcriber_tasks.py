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

import logging
import os

from celery.signals import worker_ready

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import RetryConfig
from autobot_shared.worker_loop import NO_TIMEOUT, run_in_worker_loop
from celery_app import celery_app

logger = get_logger(__name__)


@worker_ready.connect
def _prepare_media_at_startup(**_kwargs) -> None:
    from media.audio.work_dir import prepare_media_processing

    prepare_media_processing()


@celery_app.task(
    name="tasks.transcribe_recording",
    acks_late=True,
    max_retries=RetryConfig.DEFAULT_RETRIES,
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
        result = run_in_worker_loop(_run_pipeline(recording_id), timeout=NO_TIMEOUT)
    finally:
        _recycle_if_a_thread_is_stuck()
    logger.info("Celery: transcribe_recording done for recording_id=%d", recording_id)
    return result


def _recycle_if_a_thread_is_stuck() -> None:
    """Replace this worker process when its speech engine hung or a separation never ended (#23121).

    Exits here, before the task returns, so this child can take no further recording. The run's outcome is
    already stored; the task itself is acknowledged as lost. ``os._exit`` because the stuck thread never joins.
    """
    from media.audio.pipeline import whisper_engine_hung
    from transcriber.draft import separation_left_behind

    if whisper_engine_hung() or separation_left_behind():
        logger.error(
            "Speech engine or speaker separation stuck: this worker process exits so that a new one takes its place"
        )
        logging.shutdown()
        os._exit(os.EX_SOFTWARE)


async def _run_pipeline(recording_id: int) -> dict:
    """Async wrapper so the orchestrator can use await internally."""
    from transcriber.database import get_transcriber_db
    from transcriber.handover_run import RecordingDeleted, deliver_to_kb
    from transcriber.orchestrator import get_transcriber_orchestrator

    db = await get_transcriber_db()
    if await deliver_to_kb(db, recording_id):  # handed out again after a restart: transcribed, maybe not added
        return {"recording_id": recording_id, "status": "complete"}
    orchestrator = get_transcriber_orchestrator()
    try:
        result = await orchestrator.process_recording(recording_id)
    except RecordingDeleted:  # by its user, while the link was fetched: no failure
        logger.info("Recording %d was deleted while its file was fetched", recording_id)
        return {"recording_id": recording_id, "status": "deleted"}
    await deliver_to_kb(db, recording_id)
    return result
