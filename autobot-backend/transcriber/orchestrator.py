# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Transcriber Orchestrator
# Issue #9044, #9214, #10128

"""Orchestration service for the transcription pipeline."""

import asyncio
import json
import os
import time
from pathlib import Path
from typing import List, Optional

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.diarization_service import SpeakerSegment, get_diarization_service, is_diarization_available
from media.audio.disk_reserve import MediaLimitError
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.pipeline import SpeechModelStalledError, may_load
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
from transcriber.per_turn import (
    RecordingRoute,
    draft_per_turn,
    engine_hung_in,
    readable_turns,
    unrecognised_error,
    with_stretches,
)
from transcriber.turn_language import TurnLanguageRoute
from transcriber.turns import speaker_of
from voice_processing.language_detection import SOURCE_DEFAULT, detect_audio_language
from voice_processing.long_audio import fits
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
        default, used when the audio could not be heard, is no decision either: it records None, and routes only on
        this server. With a provider chosen such a recording is routed as unnamed (#24187).
        """
        detected = await detect_audio_language(audio_path=wav_path, filename_hint=filename)
        if detected is None:
            raise FileNotFoundError(f"Recording {recording_id}: extracted audio is missing: {wav_path}")
        unnamed = detected.source == SOURCE_DEFAULT and await self._external_chosen()
        routing = await self._routing(AUTO_LANGUAGE if unnamed else detected.code)  # a fallback was not stated
        recorded = None if detected.code == AUTO_LANGUAGE or detected.source == SOURCE_DEFAULT else detected.code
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
        await self._keep_a_better_transcript(recording_id, routing, draft)
        language = draft.language or language
        if not await self._publish(recording_id, run_id, draft, models, language, start_ts):
            return {"recording_id": recording_id, "status": RUN_SUPERSEDED, "duration": duration}
        return {
            "recording_id": recording_id,
            "status": RecordingStatus.COMPLETE.value,
            "segments_count": len(draft.segments),
            "language": language,
            "duration": duration,
        }

    async def _keep_a_better_transcript(self, recording_id: int, routing: str, draft: Draft) -> None:
        """Fail a run that recognised little of the speech, so the transcript already shown stays."""
        if draft.mostly_unrecognised() and await self.db.list_segments(recording_id, limit=1):
            reasons = [*draft.reasons, "most of the speech was not recognised; the earlier transcript is kept"]
            raise unrecognised_error(routing, reasons, draft.unrecognised)

    async def _record_cancelled(self, recording_id: int, run_id: int, seconds: float) -> None:
        await self.db.fail_run(recording_id, run_id, "Cancelled", "Processing was cancelled; run it again.", seconds)

    async def _language_for(self, recording: dict, wav_path: str) -> tuple[str, str | None]:
        """The language the user named for this run, else the one heard in the audio."""
        requested = recording.get("requested_language")
        if not requested:
            return await self._route_language(recording["id"], wav_path, recording["filename"])
        return await self._routing(requested), requested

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

    async def _routing(self, code: str) -> str:
        """*code* when a provider takes it, else AUTO_LANGUAGE.

        A chosen external provider is told the code all the same, so it refuses that language by name instead of
        being handed the audio as if nobody knew it (#24187).
        """
        if await self._providers_for(code):
            return code
        return code if await self._external_chosen() else AUTO_LANGUAGE

    async def _external_chosen(self) -> bool:
        return await asyncio.to_thread(self.provider_registry.external_provider_chosen) is True

    async def _judged_here_first(self, recording: dict) -> bool:
        """True when a provider is chosen and this host can hear which languages the recording holds (#23663)."""
        if recording.get("requested_language") or not await self._external_chosen():
            return False
        return await asyncio.to_thread(may_load)

    async def _turns_can_be_judged(self, recording: dict) -> bool:
        """False when each turn's language would have to be heard here and no model on this host can (#24187).

        The whole file then goes to the chosen provider, which detects the language or is told the configured one,
        and the separated speakers are placed on its result.
        """
        if recording.get("requested_language") or not await self._external_chosen():
            return True
        return await asyncio.to_thread(may_load)

    async def _provider_separates(self, routing: str, wav_path: str) -> bool:
        """True when the provider that would take this audio names the speakers itself (#23662).

        Not for audio it takes only in pieces: its speaker names do not carry from one piece to the next.
        """
        for provider in await self._providers_for(routing):
            if await asyncio.to_thread(provider.is_available):
                if getattr(provider, "diarizes", False) is not True:
                    return False
                return await asyncio.to_thread(fits, wav_path, getattr(provider, "max_audio_seconds", None))
        return False

    async def _build_draft(self, recording: dict, wav_path: str, routing: str, language: str | None) -> Draft:
        """The run's transcript. With an external provider chosen, the languages are judged here first (#23663).

        The provider then gets the whole recording only when every turn with sound is of one decided language,
        and is told that one. Otherwise it gets turns one by one, and no turn of undecided language.
        """
        if not await self._judged_here_first(recording):
            return await self._draft_with(recording, wav_path, routing, language)
        separation = await self._separation(recording, wav_path)
        judged = await asyncio.to_thread(with_stretches, wav_path, separation)
        route = TurnLanguageRoute(wav_path, routing, language)
        only = await route.only_language(await asyncio.to_thread(readable_turns, judged))
        if only is None:
            return await draft_per_turn(self.provider_registry, wav_path, judged, route)
        draft = await self._draft_with(recording, wav_path, await self._routing(only), only, separation, route)
        draft.language = only
        return draft

    async def _separation(self, recording: dict, wav_path: str) -> SeparationResult:
        """A handed-over recording is recognised like any other (#24187). Its speakers are separated only when
        asked for: separating takes memory that grows with the square of the length (#23731)."""
        if not _separates(recording):
            return SeparationResult(None)
        return await self._diarize(wav_path, recording.get("expected_speakers"))

    async def _whole_from_provider(self, recording: dict, wav_path: str, routing: str, session) -> tuple:
        """``(result, failure)`` of a provider that names speakers, given the whole file; both None: none was."""
        if not (_separates(recording) and await self._provider_separates(routing, wav_path)):
            return None, None
        try:
            return await self.provider_registry.transcribe_with_fallback(wav_path, routing, session), None
        except TranscriptionUnavailableError as exc:
            if engine_hung_in(exc):
                raise
            logger.warning("Recording %s: no provider took the whole file: %s", recording.get("id"), exc)
            return None, exc

    async def _draft_with(
        self, recording: dict, wav_path: str, routing: str, language: str | None, separation=None, route=None
    ) -> Draft:
        """Per speaker turn when separation ran; the whole file otherwise, or when configured (#23662).

        A provider that names speakers gets the whole file first. When its result comes back without them,
        or none could take it, the turns go one by one, and *session* keeps a second third party out.
        *separation* and *route* are what the languages were already judged with.
        """
        session = ExternalSession()
        whole, failure = await self._whole_from_provider(recording, wav_path, routing, session)
        if failure is not None and session.given_up:
            raise failure  # the provider may have taken the audio: it is not sent a second time
        if whole and provider_diarizes(whole.provider, whole.segments):
            return draft_from_provider(whole.provider, whole.segments)
        separation = separation or await self._separation(recording, wav_path)
        per_turn = env("AUTOBOT_TRANSCRIBER_SEGMENTATION") != "whole_file" and separation.turns
        if per_turn and await self._turns_can_be_judged(recording):
            route = route or self._turn_route(recording, wav_path, routing, language)
            return await draft_per_turn(self.provider_registry, wav_path, separation, route, session)
        if failure is not None:
            raise failure  # no turns to try instead
        whole = whole or await self.provider_registry.transcribe_with_fallback(wav_path, routing)
        if provider_diarizes(whole.provider, whole.segments):
            return draft_from_provider(whole.provider, whole.segments)
        return draft_from_whole_file(whole.provider, whole.segments, separation)

    def _turn_route(self, recording: dict, wav_path: str, routing: str, language: str | None):
        """A language the user asked for holds for every turn; otherwise each turn is heard (#23663)."""
        if recording.get("requested_language"):
            return RecordingRoute(routing, language)
        return TurnLanguageRoute(wav_path, routing, language)


def _separates(recording: dict) -> bool:
    return handover_of(recording) is None or bool(recording.get("expected_speakers"))


def _run_metadata(draft: Draft, models: list) -> dict:
    """What is stored with this run's version: separation outcome and the local model used (#23664)."""
    noted = [c for c in models if c.note]  # a turn in another language must not hide a fallback (#20110)
    choice = (noted or models)[-1] if models else None
    return {
        "separation_status": draft.separation.status,
        "separation_reason": draft.separation.reason,
        "failed_turns": draft.failed_turns,
        "noise_turns": draft.noise_turns,
        "unrecognised_turns": json.dumps(draft.unrecognised) if draft.unrecognised else None,
        "speech_model": choice.model_id if choice else None,
        "speech_model_revision": choice.revision if choice else None,
        "speech_model_note": choice.note if choice else None,
    }


def _failure_reason(exc: Exception) -> str:
    """User-facing reason; a media limit and provider outages are named (#17778), everything else stays generic."""
    if isinstance(exc, (MediaLimitError, SpeechModelStalledError)):
        return str(exc)
    if isinstance(exc, TranscriptionUnavailableError):
        turns = "".join(f"; {start:.2f}-{end:.2f}s {code}" for start, end, code in exc.unrecognised)
        reasons = "; ".join(exc.reasons) + turns
        return f"No speech provider could transcribe this recording — {reasons} [{exc.code}]"  # the page reads the code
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
