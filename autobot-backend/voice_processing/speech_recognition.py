# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Speech Recognition Engine

Handles audio-to-text conversion using speech recognition libraries.
Extracted from voice_processing_system.py as part of Issue #381 god class refactoring.
"""

import asyncio
import logging
import time
from importlib.util import find_spec
from typing import Any, Dict, List, Optional

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_constants import VoiceRecognitionConfig
from constants.speech_constants import GOOGLE_WEB_SPEECH_URL
from memory import TaskPriority  # canonical enum (#10626)
from task_execution_tracker import get_task_tracker
from voice_processing.hallucination_filter import is_silence_hallucination, peak_window_rms
from voice_processing.models import AudioInput, SpeechRecognitionResult
from voice_processing.providers import ProviderUnavailable, confirm_still_chosen
from voice_processing.speech_audio import SpeechAudio
from voice_processing.speech_detection import (
    UNAVAILABLE,
    SpeechDetection,
    SpeechDetectionUnavailable,
    detect_speech,
)
from voice_processing.types import SpeechQuality

logger = get_logger(__name__)

#: The language a voice command is heard in when the caller names none; the status probe asks about it (#23678).
DEFAULT_COMMAND_LANGUAGE = "en"


def local_unavailable_reason() -> str:
    """Why local Sphinx recognition cannot run: "not installed" only when pocketsphinx really is not (#24379)."""
    if find_spec("pocketsphinx") is None:
        return (
            "Local recognition is not available: pocketsphinx is not installed, and the install does not "
            "bring it (it has no package for this Python, #24379)"
        )
    return "Local recognition is not available: pocketsphinx is installed but could not run"


class SpeechRecognitionEngine:
    """Speech recognition and transcription engine"""

    #: Whether audio may go to Google. Only a caller the user explicitly chose sets it (#18229, 2026-10-31).
    use_google = False

    #: What results report as their engine.
    engine_name = "speech_recognition"

    @property
    def has_recognition(self) -> bool:
        """Whether transcripts come from a real recognizer rather than the placeholder."""
        return self.recognizer is not None

    def __init__(self, use_google: bool = False):
        """Initialize the recognizer; local Sphinx only unless *use_google*."""
        self.use_google = use_google
        self.recognizer = None
        self.language_detector = None
        self.noise_reducer = None

        # Initialize speech recognition components
        self._initialize_speech_recognition()

        logger.info("Speech Recognition Engine initialized")

    def _initialize_speech_recognition(self):
        """Initialize speech recognition components"""
        try:
            # Try to import speech_recognition library
            import speech_recognition as sr

            self.recognizer = sr.Recognizer()
            # Without it a call to the external recogniser waits for ever, on a thread of the shared pool (#16807).
            self.recognizer.operation_timeout = env("AUTOBOT_STT_EXTERNAL_TIMEOUT_SECONDS")

            # Configure recognizer settings
            self.recognizer.energy_threshold = VoiceRecognitionConfig.ENERGY_THRESHOLD
            self.recognizer.dynamic_energy_threshold = True
            self.recognizer.pause_threshold = VoiceRecognitionConfig.PAUSE_THRESHOLD
            self.recognizer.phrase_threshold = VoiceRecognitionConfig.PHRASE_THRESHOLD

            logger.info("SpeechRecognition library loaded successfully")

        except ImportError:
            logger.warning("SpeechRecognition library not available")
            self.recognizer = None

        try:
            # Try to initialize language detection
            # from langdetect import detect
            logger.info("Language detection available")
        except ImportError:
            logger.warning("Language detection not available")

    async def _run_parallel_analysis(self, audio_input: AudioInput, language: str = "en") -> tuple:
        """Issue #665: Extracted from transcribe_audio to reduce function length.

        Run audio analysis operations in parallel for better performance.
        All operations are independent and only read from audio_input.
        """
        if self.has_recognition:
            return await self._analyse_and_recognise(audio_input, language)
        # Run parallel operations without speech recognition
        audio_quality, noise_level, detection = await asyncio.gather(
            self._analyze_audio_quality(audio_input),
            self._calculate_noise_level(audio_input),
            self._detect_speech_segments(audio_input),
        )
        # Fallback when speech recognition not available
        transcription_result = {
            "transcription": "[Speech recognition not available]",
            "confidence": 0.0,
            "alternatives": [],
            "language": "unknown",
        }
        return audio_quality, noise_level, transcription_result, detection

    async def _analyse_and_recognise(self, audio_input: AudioInput, language: str) -> list:
        """Quality, noise, transcript and detection together, the last two over one decoding of the audio."""
        audio = SpeechAudio(audio_input)
        detection = asyncio.ensure_future(self._detect_speech_segments(audio_input, audio))
        try:
            return await asyncio.gather(
                self._analyze_audio_quality(audio_input),
                self._calculate_noise_level(audio_input),
                self._perform_speech_recognition(audio_input, language, audio),
                detection,
            )
        except BaseException:
            detection.cancel()  # no result to time: a scan still queued must not hold the scanner for it
            raise

    def _build_recognition_result(
        self,
        audio_input: AudioInput,
        transcription_result: Dict[str, Any],
        detection: SpeechDetection,
        audio_quality: Any,
        noise_level: float,
        processing_time: float,
    ) -> SpeechRecognitionResult:
        """Issue #665: Extracted from transcribe_audio to reduce function length.

        Build the SpeechRecognitionResult from analysis outputs. The metadata keeps audio that holds no speech
        apart from audio that was not scanned, by choice or by failure (#16807).
        """
        return SpeechRecognitionResult(
            audio_id=audio_input.audio_id,
            transcription=transcription_result["transcription"],
            confidence=transcription_result["confidence"],
            language=transcription_result["language"],
            alternative_transcriptions=transcription_result["alternatives"],
            speech_segments=detection.segments,
            audio_quality=audio_quality,
            noise_level=noise_level,
            processing_time=processing_time,
            metadata={
                "original_metadata": audio_input.metadata,
                "processing_timestamp": time.time(),
                "engine": self.engine_name if self.has_recognition else "placeholder",
                "speech_detection": detection.status,
            },
        )

    def _signal_peak_rms(self, audio_input: AudioInput) -> Optional[float]:
        """Peak short-window RMS of the raw audio, or None when unmeasurable.

        Issue #13104 review C: this deliberately does NOT reuse `noise_level`.
        That value comes from `_calculate_noise_level`, whose name and result
        field both say "background noise". It happens to compute full-signal
        RMS today, so passing it as speech energy worked by luck — the day
        anyone makes it measure what it is named after, the gate would invert
        and a quiet room would discard every transcript.
        """
        samples = audio_input.audio_data
        if not isinstance(samples, np.ndarray):
            return None
        if samples.ndim == 2:  # one column per channel: measured as the recognisers hear it, mixed to mono
            samples = samples.mean(axis=1)
        return peak_window_rms(samples, audio_input.sample_rate)

    def _discard_silence_artifacts(
        self, transcription_result: Dict[str, Any], audio_input: AudioInput
    ) -> Dict[str, Any]:
        """Blank out a transcript that is a silence hallucination. Issue #13104.

        Returning an empty transcription rather than raising keeps the audio
        quality, noise level and segment metadata intact for callers, while
        ensuring no phantom turn is committed from ambient noise.
        """
        if not self.has_recognition:
            # The placeholder transcript is diagnostic text, not a user turn.
            return transcription_result

        transcript = transcription_result.get("transcription", "")
        # This is the language that was *requested* of the recogniser and echoed
        # back, not one the engine detected — naming it "detected" would invite
        # trusting it as evidence.
        requested_language = transcription_result.get("language")
        rms = self._signal_peak_rms(audio_input)
        if not is_silence_hallucination(transcript, requested_language, rms=rms):
            return transcription_result

        logger.info(
            "Discarded STT silence artifact %r instead of committing a user turn (audio_id=%s)",
            transcript,
            audio_input.audio_id,
        )
        return {
            **transcription_result,
            "transcription": "",
            "confidence": 0.0,
            "silence_artifact_discarded": True,
        }

    async def transcribe_audio(
        self, audio_input: AudioInput, language: str = DEFAULT_COMMAND_LANGUAGE
    ) -> SpeechRecognitionResult:
        """Transcribe audio to text using speech recognition.

        Args:
            language: BCP-47 language code (e.g. "en", "de"). Defaults to "en".
        """

        async with get_task_tracker().track_task(
            "Speech Recognition",
            f"Transcribing audio: {audio_input.audio_id}",
            agent_type="voice_processing",
            priority=TaskPriority.HIGH,
            inputs={
                "audio_id": audio_input.audio_id,
                "duration": audio_input.duration,
                "sample_rate": audio_input.sample_rate,
                "language": language,
            },
        ) as task_context:
            start_time = time.time()

            try:
                (
                    audio_quality,
                    noise_level,
                    transcription_result,
                    detection,
                ) = await self._run_parallel_analysis(audio_input, language)
                transcription_result = self._discard_silence_artifacts(transcription_result, audio_input)
                processing_time = time.time() - start_time

                result = self._build_recognition_result(
                    audio_input,
                    transcription_result,
                    detection,
                    audio_quality,
                    noise_level,
                    processing_time,
                )

                task_context.set_outputs(
                    {
                        "transcription": result.transcription,
                        "confidence": result.confidence,
                        "audio_quality": result.audio_quality.value,
                        "processing_time": processing_time,
                    }
                )

                logger.info(
                    f"Speech recognition completed: {audio_input.audio_id}, " f"confidence: {result.confidence:.2f}"
                )
                return result

            except Exception as e:
                task_context.set_outputs({"error": "Speech recognition failed"})
                logger.error("Speech recognition failed: %s", e)
                raise

    def _evaluate_audio_quality(self, audio_input: AudioInput) -> SpeechQuality:
        """Evaluate audio quality based on sample rate and duration (Issue #315 - extracted helper)."""
        # Check sample rate quality
        if audio_input.sample_rate < 8000:
            return SpeechQuality.POOR
        if audio_input.sample_rate < 16000:
            return SpeechQuality.FAIR

        # Check duration quality
        if audio_input.duration < 0.5:
            return SpeechQuality.POOR
        if audio_input.duration > 30:
            return SpeechQuality.FAIR  # Very long audio might have quality issues

        return SpeechQuality.GOOD

    async def _analyze_audio_quality(self, audio_input: AudioInput) -> SpeechQuality:
        """Analyze audio quality for speech recognition (Issue #315 - refactored depth 5 to 2)."""
        try:
            return self._evaluate_audio_quality(audio_input)
        except Exception as e:
            logger.debug("Audio quality analysis failed: %s", e)
            return SpeechQuality.UNKNOWN

    async def _calculate_noise_level(self, audio_input: AudioInput) -> float:
        """Calculate background noise level in audio"""
        try:
            if isinstance(audio_input.audio_data, np.ndarray):
                # Calculate RMS (Root Mean Square) as noise estimate
                rms = np.sqrt(np.mean(audio_input.audio_data**2))
                return float(rms)
            else:
                return 0.5  # Default noise level

        except Exception as e:
            logger.debug("Noise level calculation failed: %s", e)
            return 0.5

    def _try_google_recognition(self, audio_data, language: str = "en") -> List[Dict[str, Any]]:
        """Try Google speech recognition (Issue #298 - extracted helper).

        ``UnknownValueError`` is the recognizer's own "no speech here" and yields no results.
        A ``RequestError`` (network, quota, key) and anything else PROPAGATES: it is a failure,
        not silence, and the caller's fallback chain must be able to tell them apart (#17778).
        """
        import speech_recognition as sr

        results = []
        try:
            result = self.recognizer.recognize_google(audio_data, language=language, show_all=True)
        except sr.UnknownValueError:
            return results
        if not result or "alternative" not in result:
            return results
        for alt in result["alternative"]:
            results.append(
                {
                    "text": alt.get("transcript", ""),
                    "confidence": alt.get("confidence", 0.0),
                    "engine": "google",
                }
            )
        return results

    def _try_sphinx_recognition(self, audio_data, required: bool = False) -> List[Dict[str, Any]]:
        """Try Sphinx offline recognition (Issue #298 - extracted helper).

        Sphinx is an optional offline second opinion: an absent backend (``ImportError`` or the
        library's ``RequestError`` for a missing install) means "not available", and
        ``UnknownValueError`` means no speech. Any other error propagates (#17778). When Sphinx is the only
        recogniser (*required*), an absent backend raises :class:`ProviderUnavailable`, never "no speech".
        """
        import speech_recognition as sr

        try:
            text = self.recognizer.recognize_sphinx(audio_data)
        except sr.UnknownValueError:
            return []
        except (ImportError, sr.RequestError) as e:
            logger.debug("Sphinx backend unavailable: %s", e)
            if required:
                raise ProviderUnavailable(local_unavailable_reason()) from e
            return []
        return [
            {
                "text": text,
                "confidence": 0.7,  # Sphinx doesn't provide confidence
                "engine": "sphinx",
            }
        ]

    async def _recognize_audio(self, audio_data, language: str) -> List[Dict[str, Any]]:
        """Local Sphinx; Google first only with ``use_google`` and when the egress policy allows it (#18229).

        Owner rulings of 2026-10-30/31: audio leaves only when the user explicitly chose an external provider.
        Both recognisers block until they have an answer, so they run in a thread (#16807).
        """
        if not self.use_google:
            return await asyncio.to_thread(self._try_sphinx_recognition, audio_data, required=True)
        try:
            await assert_egress_policy(GOOGLE_WEB_SPEECH_URL)
        except EgressBlockedError as exc:
            logger.warning("Google recognition refused by the egress policy: %s", exc)
            return await asyncio.to_thread(self._try_sphinx_recognition, audio_data, required=True)
        heard = await asyncio.to_thread(self._send_to_google, audio_data, language)
        return heard or await asyncio.to_thread(self._try_sphinx_recognition, audio_data)

    def _send_to_google(self, audio_data, language: str) -> List[Dict[str, Any]]:
        """The choice check and the send in one thread job: nothing can queue between them (#16807). BLOCKING."""
        confirm_still_chosen("Generic")  # after every wait, right before the send
        return self._try_google_recognition(audio_data, language)

    async def _perform_speech_recognition(
        self, audio_input: AudioInput, language: str = "en", audio: Optional[SpeechAudio] = None
    ) -> Dict[str, Any]:
        """Perform actual speech recognition (#1329: language passthrough).

        Returns the empty result ONLY when the recognizers ran and heard nothing. A missing
        recognizer raises :class:`ProviderUnavailable`; a recognizer error propagates (#17778).
        """
        empty_result = {
            "transcription": "",
            "confidence": 0.0,
            "alternatives": [],
            "language": "unknown",
        }

        if self.recognizer is None:
            raise ProviderUnavailable("SpeechRecognition library not available")

        samples = await (audio or SpeechAudio(audio_input)).samples()
        audio_data = self._convert_to_audio_data(samples)
        transcription_results = await self._recognize_audio(audio_data, language)
        if not transcription_results:
            return empty_result

        best_result = max(transcription_results, key=lambda x: x["confidence"])
        return {
            "transcription": best_result["text"],
            "confidence": best_result["confidence"],
            "alternatives": transcription_results[1:],
            "language": language,
        }

    def _convert_to_audio_data(self, samples: np.ndarray):
        """Mono *samples* at ``STT_SAMPLE_RATE`` as speech_recognition ``AudioData``: 16-bit PCM."""
        import speech_recognition as sr

        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        return sr.AudioData(pcm, STT_SAMPLE_RATE, 2)

    async def _detect_speech_segments(
        self, audio_input: AudioInput, audio: Optional[SpeechAudio] = None
    ) -> SpeechDetection:
        """Where the speech is (Silero VAD, #16807).

        Segments only time the transcript, so a failure here is logged and never discards the words.
        """
        try:
            return await detect_speech(audio_input, audio)
        except SpeechDetectionUnavailable as e:
            # Once per process: every later request would say the same (#16807).
            log_once(logger, logging.WARNING, "no-detection", "%s; not repeated by this process", e, exc_info=True)
        except asyncio.TimeoutError:
            logger.warning("Speech detection did not answer in time (audio_id=%s)", audio_input.audio_id)
        except Exception:  # the model runtime raises its own exception types
            logger.warning("Speech detection failed (audio_id=%s)", audio_input.audio_id, exc_info=True)
        return SpeechDetection(UNAVAILABLE)
