# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Transcriber Orchestrator
# Issue #9044, #9214, #10128

"""Orchestration service for the transcription pipeline."""

import asyncio
import os
import time
from pathlib import Path
from typing import List, Optional

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.diarization_service import SpeakerSegment, get_diarization_service, is_diarization_available
from media.audio.disk_reserve import MediaLimitError
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.pipeline import SpeechModelStalledError
from media.audio.recorded_model import tracking_models
from media.audio.work_dir import decode_work_dir
from transcriber.database import Database, get_transcriber_db
from transcriber.db_people import seed_placeholders
from transcriber.draft import (
    SEPARATION_BY_PROVIDER,
    SEPARATION_RAN,
    SINGLE_SPEAKER_LABEL,
    Draft,
    SeparationResult,
    draft_from_provider,
    draft_from_whole_file,
    library_missing,
    provider_diarizes,
    run_separation,
    store_draft,
)
from transcriber.handover_run import fetch_source, handover_of
from transcriber.models import RecordingStatus
from transcriber.per_turn import RecordingRoute, draft_per_turn, engine_hung_in
from transcriber.turn_language import TurnLanguageRoute
from transcriber.turns import speaker_of
from voice_processing.language_detection import SOURCE_DEFAULT, detect_audio_language
from voice_processing.providers import (
    AUTO_LANGUAGE,
    ExternalSession,
    TranscriptionUnavailableError,
    TranscriptSegment,
    get_speech_provider_registry,
)

logger = get_logger(__name__)

#: The task result of a run whose transcript was not shown: another run or a correction took its place.
RUN_SUPERSEDED = "superseded"


class TranscriberOrchestrator:
    """Orchestrates the transcription pipeline with speaker diarization."""

    def __init__(self, db: Optional[Database] = None):
        self.db = db
        self.ffmpeg_service = get_ffmpeg_service()
        self.diarization_service = get_diarization_service()
        self.provider_registry = get_speech_provider_registry()

    async def _route_language(self, recording_id: int, wav_path: str, filename: str) -> tuple[str, str | None]:
        """The language to route the transcription on, and the one to record (#22302).

        A decided language with no registered provider (one Whisper hears but no provider covers), and
        audio nobody could decide, are both routed as AUTO_LANGUAGE: Whisper transcribes with no hint.
        The recorded language is the decided code. Undecided audio records None, not its below-threshold
        guess, so a stored language is never a guess passed off as a decision, nor the routing key. The configured
        default, used when the audio could not be heard, is no decision either: it routes, and records None.
        """
        detected = await detect_audio_language(audio_path=wav_path, filename_hint=filename)
        if detected is None:
            raise FileNotFoundError(f"Recording {recording_id}: extracted audio is missing: {wav_path}")
        routing = detected.code if await self._providers_for(detected.code) else AUTO_LANGUAGE
        recorded = None if detected.uncertain or detected.source == SOURCE_DEFAULT else detected.code
        logger.info(
            "Recording %d: language=%s routed=%s source=%s confidence=%s",
            recording_id,
            recorded,
            routing,
            detected.source,
            detected.confidence,
        )
        return routing, recorded

    async def process_recording(self, recording_id: int) -> dict:
        """Run a pending recording through the pipeline and publish the result as a new version.

        Extract audio, decide the language, separate speakers, transcribe, then store. Nothing the user
        can see changes until the whole run has succeeded (#23666).
        """
        if self.db is None:
            self.db = await get_transcriber_db()
        recording = await self.db.get_recording(recording_id)
        if recording is None:
            raise ValueError(f"Recording {recording_id} not found")
        refusal = f"Recording {recording_id} is not pending (current: {recording['status']})"
        if recording["status"] != RecordingStatus.PENDING.value:
            raise ValueError(refusal)
        run_id = await self.db.claim_run(recording_id, time.time(), queued_run=recording["run_id"])
        if run_id is None:  # claimed, cancelled or replaced between the read and the claim
            raise ValueError(refusal)
        beat = asyncio.create_task(self._heartbeats(recording_id, run_id))
        try:
            return await self._run(recording, run_id)
        finally:
            beat.cancel()

    async def _heartbeats(self, recording_id: int, run_id: int) -> None:
        while True:
            await asyncio.sleep(env("AUTOBOT_TRANSCRIBER_HEARTBEAT_SECONDS"))
            try:
                await self.db.heartbeat(recording_id, run_id, time.time())
            except Exception:  # one failed write must not end the beat: the run would then look dead
                logger.warning("Heartbeat for recording %d was not written", recording_id, exc_info=True)

    async def _run(self, recording: dict, run_id: int) -> dict:
        recording_id, start_ts = recording["id"], time.monotonic()
        try:
            recording = {**recording, "filepath": await fetch_source(self.db, recording)}
            _validate_file_path(recording["filepath"])  # after the claim, so a refusal is recorded
            with decode_work_dir() as work_dir:
                wav_path = await self._extract_audio(recording_id, recording["filepath"], work_dir)
                return await self._process_audio(recording, run_id, wav_path, start_ts)
        except asyncio.CancelledError:
            await asyncio.shield(self._record_cancelled(recording_id, run_id, time.monotonic() - start_ts))
            raise
        except Exception as exc:
            failure_stage = type(exc).__name__
            logger.error("Recording %d failed at %s", recording_id, failure_stage)
            await self.db.fail_run(
                recording_id, run_id, failure_stage, _failure_reason(exc), time.monotonic() - start_ts
            )
            raise

    async def _process_audio(self, recording: dict, run_id: int, wav_path: str, start_ts: float) -> dict:
        recording_id = recording["id"]
        duration = await self.ffmpeg_service.get_audio_duration(wav_path)
        await self.db.update_recording_duration(recording_id, duration)
        logger.info("Recording %d: audio duration=%.2fs", recording_id, duration)
        has_video = await self.ffmpeg_service.has_video_stream(recording["filepath"])
        await self.db.update_recording_fields(recording_id, has_video=None if has_video is None else int(has_video))
        routing, language = await self._language_for(recording, wav_path)
        with tracking_models() as models:
            draft = await self._build_draft(recording, wav_path, routing, language)
        if not await self._publish(recording_id, run_id, draft, models, language, start_ts):
            return {"recording_id": recording_id, "status": RUN_SUPERSEDED, "duration": duration}
        return {
            "recording_id": recording_id,
            "status": RecordingStatus.COMPLETE.value,
            "segments_count": len(draft.segments),
            "language": language,
            "duration": duration,
        }

    async def _record_cancelled(self, recording_id: int, run_id: int, seconds: float) -> None:
        await self.db.fail_run(recording_id, run_id, "Cancelled", "Processing was cancelled; run it again.", seconds)

    async def _language_for(self, recording: dict, wav_path: str) -> tuple[str, str | None]:
        """The language the user named for this run, else the one heard in the audio."""
        requested = recording.get("requested_language")
        if not requested:
            return await self._route_language(recording["id"], wav_path, recording["filename"])
        routing = requested if await self._providers_for(requested) else AUTO_LANGUAGE
        return routing, requested

    async def _publish(
        self, recording_id: int, run_id: int, draft: Draft, models: list, language: str | None, start_ts: float
    ) -> bool:
        """Store the draft as a new version, then point the recording at it; False when it may no longer be shown."""
        await self.db.keep_current_version(recording_id)
        version, speaker_count = await store_draft(self.db, recording_id, draft, language)
        done = {
            "language": language,
            "speaker_count": speaker_count,
            "process_seconds": time.monotonic() - start_ts,
            "engine": draft.engine,
            **_run_metadata(draft, models),
        }
        named_apart = draft.separation.status in (SEPARATION_RAN, SEPARATION_BY_PROVIDER)
        seed = seed_placeholders if named_apart else None
        if not await self.db.publish_run(recording_id, run_id, version, done, also=seed):
            logger.warning("Recording %d: run %d was superseded; its result is not shown", recording_id, run_id)
            return False
        logger.info(
            "Recording %d complete: speakers=%d segments=%d engine=%s",
            recording_id,
            speaker_count,
            len(draft.segments),
            draft.engine,
        )
        return True

    # ── private helpers ───────────────────────────────────────────────────────

    async def _extract_audio(self, recording_id: int, filepath: str, work_dir: str) -> str:
        """Extract audio to a WAV file in *work_dir*; return its path."""
        logger.info("Recording %d: extracting audio from %s", recording_id, filepath)
        tmp_path = os.path.join(work_dir, "extracted.wav")
        await self.ffmpeg_service.extract_audio(input_path=filepath, output_path=tmp_path)
        return tmp_path

    async def _diarize(self, wav_path: str, expected_speakers: int | None = None) -> SeparationResult:
        """Separate speakers; the result says whether it ran (#23661)."""
        if not is_diarization_available():
            return library_missing()
        return await run_separation(self.diarization_service, wav_path, expected_speakers)

    async def _providers_for(self, language: str) -> list:
        """The registry's chain for *language*, off the loop: it reads the saved provider choice from disk."""
        return await asyncio.to_thread(self.provider_registry.get_all_providers, language)

    async def _provider_separates(self, routing: str) -> bool:
        """True when the provider that would take this audio names the speakers itself (#23662)."""
        for provider in await self._providers_for(routing):
            if await asyncio.to_thread(provider.is_available):
                return getattr(provider, "diarizes", False) is True
        return False

    async def measure_file(self, media_path: str, work_dir: str, language: str | None) -> tuple[Draft, list, str]:
        """The draft this pipeline makes of *media_path* on this host alone, stored nowhere (#23654).

        Returns ``(draft, model choices, language routed on)``. Speakers are always separated, and no external
        provider is sent anything. *language* is one the run is asked for; None: it is detected.
        """
        wav_path = os.path.join(work_dir, "extracted.wav")
        await self.ffmpeg_service.extract_audio(input_path=media_path, output_path=wav_path)
        recording = {"id": 0, "filename": "recording", "requested_language": language}
        routing, heard = await self._language_for(recording, wav_path)
        with tracking_models() as models:
            draft = await self._build_draft(recording, wav_path, routing, heard, local_only=True)
        return draft, models, routing

    async def _build_draft(
        self, recording: dict, wav_path: str, routing: str, language: str | None, *, local_only: bool = False
    ) -> Draft:
        """Per speaker turn when separation ran; the whole file otherwise, or when configured (#23662).

        A provider that names speakers gets the whole file first. When its result comes back without them,
        or when no provider could take the whole file, the turns are transcribed one by one, and *session* keeps a
        second third party out.
        """
        expected = recording.get("expected_speakers")
        # A handed-over recording's audio stays on this host, and its speakers are separated only when asked
        # for: separating takes memory that grows with the square of the length (#23731).
        handed_over = handover_of(recording) is not None
        separate = not handed_over or bool(expected)
        local_only = local_only or handed_over
        session, whole, failure = ExternalSession(given_up=local_only), None, None
        if separate and await self._provider_separates(routing):
            try:
                whole = await self.provider_registry.transcribe_with_fallback(wav_path, routing, session)
            except TranscriptionUnavailableError as exc:
                if engine_hung_in(exc):
                    raise
                failure = exc
                logger.warning("Recording %s: no provider took the whole file: %s", recording.get("id"), exc)
            if whole and provider_diarizes(whole.provider, whole.segments):
                return draft_from_provider(whole.provider, whole.segments)
        separation = await self._diarize(wav_path, expected) if separate else SeparationResult(None)
        if env("AUTOBOT_TRANSCRIBER_SEGMENTATION") != "whole_file" and separation.turns:
            route = self._turn_route(recording, wav_path, routing, language)
            return await draft_per_turn(self.provider_registry, wav_path, separation, route, session)
        if failure is not None:
            raise failure  # no turns to try instead
        only = session if local_only else None
        whole = whole or await self.provider_registry.transcribe_with_fallback(wav_path, routing, only)
        if provider_diarizes(whole.provider, whole.segments):
            return draft_from_provider(whole.provider, whole.segments)
        return draft_from_whole_file(whole.provider, whole.segments, separation)

    def _turn_route(self, recording: dict, wav_path: str, routing: str, language: str | None):
        """A language the user asked for holds for every turn; otherwise each turn is heard (#23663)."""
        if recording.get("requested_language"):
            return RecordingRoute(routing, language)
        return TurnLanguageRoute(wav_path, routing, language)


def _run_metadata(draft: Draft, models: list) -> dict:
    """What is stored with this run's version: separation outcome and the local model used (#23664)."""
    noted = [c for c in models if c.note]  # a turn in another language must not hide a fallback (#20110)
    choice = (noted or models)[-1] if models else None
    return {
        "separation_status": draft.separation.status,
        "separation_reason": draft.separation.reason,
        "failed_turns": draft.failed_turns,
        "noise_turns": draft.noise_turns,
        "speech_model": choice.model_id if choice else None,
        "speech_model_revision": choice.revision if choice else None,
        "speech_model_note": choice.note if choice else None,
    }


def _failure_reason(exc: Exception) -> str:
    """User-facing reason; a media limit and provider outages are named (#17778), everything else stays generic."""
    if isinstance(exc, (MediaLimitError, SpeechModelStalledError)):
        return str(exc)
    if isinstance(exc, TranscriptionUnavailableError):
        return "No speech provider could transcribe this recording — " + "; ".join(exc.reasons)
    return "Processing failed — see backend logs"


def _validate_file_path(filepath: str) -> None:
    """Raise ValueError for insecure or missing paths (Issue #9214)."""
    from transcriber.upload_security import get_upload_base_dir

    if not Path(filepath).is_absolute():
        raise ValueError(f"Path must be absolute: {filepath}")
    upload_base = get_upload_base_dir()
    try:
        Path(filepath).resolve().relative_to(upload_base)
    except ValueError:
        raise ValueError(f"Path traversal blocked: {filepath} not in {upload_base}")
    if not Path(filepath).exists():
        raise ValueError(f"File not found: {filepath}")
    if Path(filepath).is_symlink():
        raise ValueError(f"Symlinks not allowed: {filepath}")


def _assign_speaker(seg: TranscriptSegment, diar_segments: List[SpeakerSegment]) -> str:
    """The speaker label with the most time-overlap with *seg*; SPEAKER_00 when separation gave none."""
    return speaker_of(seg.start_time, seg.end_time, diar_segments, SINGLE_SPEAKER_LABEL)


# ── Singleton ──────────────────────────────────────────────────────────────────

_orchestrator: Optional[TranscriberOrchestrator] = None


def get_transcriber_orchestrator() -> TranscriberOrchestrator:
    """Return (or create) the module-level orchestrator singleton, with the speech providers registered.

    The Celery worker, which runs every transcription, never runs the backend lifespan that registers the
    speech providers, so its registry stayed empty and every recording failed "No speech provider available
    for language: auto" (#23498). The first call registers them through the one shared path. It is
    idempotent, so the backend, whose lifespan already registered them, registers nothing twice. Imported
    here rather than at module level: a registration error then fails the task that needed the providers.
    """
    global _orchestrator
    if _orchestrator is None:
        from voice_processing.providers.registry_init import initialize_providers

        initialize_providers()
        _orchestrator = TranscriberOrchestrator()
    return _orchestrator
