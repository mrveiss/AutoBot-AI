# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the speech is in a piece of audio, found on the server with Silero VAD (#16807).

The model ships inside the ``silero-vad`` package (MIT, version in ``constraints/shared.txt``), so nothing is
downloaded at run time. It only times speech: which provider transcribes is not decided here, and audio never
leaves the host.

Scans run one at a time on a thread of their own, so a caller that waits holds no thread of the default pool. The
wait has a limit: a scan still queued then never starts, and one already running finishes unread, because a thread
cannot be stopped.
"""

import asyncio
import contextlib
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as ScanTimeout
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.env_utils import env_unit_interval
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import VoiceRecognitionConfig
from voice_processing.models import AudioInput
from voice_processing.speech_audio import SpeechAudio, stated_seconds

logger = get_logger(__name__)

#: Speech probability at or above which the model calls a frame speech.
SPEECH_THRESHOLD = env_unit_interval("AUTOBOT_VAD_SPEECH_THRESHOLD", 0.5)

#: What became of a detection: the audio was scanned, deliberately not scanned, or could not be scanned.
RAN, SKIPPED, UNAVAILABLE = "ran", "skipped", "unavailable"

#: One thread: the model keeps state between frames, so one recording is scanned at a time.
_scanner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-detection")
_model = None

#: Set while the caller times the speech itself, so that the same audio is not scanned a second time.
_TIMED_BY_CALLER: ContextVar[bool] = ContextVar("speech_timed_by_caller", default=False)


@dataclass(frozen=True)
class SpeechDetection:
    """Outcome of one detection. ``segments`` can be non-empty only when ``status`` is :data:`RAN`."""

    status: str
    segments: List[Dict[str, Any]] = field(default_factory=list)


class SpeechDetectionUnavailable(RuntimeError):
    """The speech detection package is not installed on this host."""


def _load_model():
    """The Silero model, loaded once. Only the scanner thread calls it."""
    global _model
    if _model is None:
        try:
            import torch

            threads = torch.get_num_threads()
            try:
                from silero_vad import load_silero_vad

                _model = load_silero_vad(onnx=True)
            finally:
                # Importing silero_vad sets torch to one thread for the whole process; the other models keep theirs.
                torch.set_num_threads(threads)
        except ImportError as exc:
            raise SpeechDetectionUnavailable("Speech detection is not available: install silero-vad") from exc
    return _model


def _speech_timestamps(samples: np.ndarray) -> List[Dict[str, int]]:
    """``{"start", "end"}`` sample offsets of each stretch of speech in 16 kHz mono *samples*. BLOCKING."""
    model = _load_model()
    import torch
    from silero_vad import get_speech_timestamps

    return get_speech_timestamps(
        torch.from_numpy(samples),
        model,
        threshold=SPEECH_THRESHOLD,
        sampling_rate=STT_SAMPLE_RATE,
        min_silence_duration_ms=int(VoiceRecognitionConfig.PAUSE_THRESHOLD * 1000),
    )


def _scan(samples: np.ndarray) -> SpeechDetection:
    """The speech in *samples*, in seconds. BLOCKING; runs on the scanner thread."""
    segments = [
        {
            "start_time": found["start"] / STT_SAMPLE_RATE,
            "end_time": found["end"] / STT_SAMPLE_RATE,
            "type": "speech",
        }
        for found in _speech_timestamps(samples)
    ]
    return SpeechDetection(RAN, segments)


def finds_no_speech(samples: np.ndarray) -> bool:
    """True only when the detector scanned these 16 kHz mono *samples* and found no speech. BLOCKING (#22302).

    For a caller already on a worker thread. False when it cannot tell: no package, a failed scan, or no
    answer within ``AUTOBOT_VAD_WAIT_SECONDS``.
    """
    scan = _scanner.submit(_scan, np.array(samples, dtype=np.float32))
    try:
        return not scan.result(env("AUTOBOT_VAD_WAIT_SECONDS")).segments
    except SpeechDetectionUnavailable:
        logger.info("Speech detection is not installed; only the silence floor is applied")
    except ScanTimeout:
        scan.cancel()
        logger.warning("Speech detection did not answer in time; only the silence floor is applied")
    except Exception as exc:
        logger.warning("Speech detection failed: %s", type(exc).__name__)
    return False


@contextlib.contextmanager
def timed_by_caller() -> Iterator[None]:
    """Within the block, :func:`detect_speech` answers :data:`SKIPPED`: the caller scans this audio itself."""
    token = _TIMED_BY_CALLER.set(True)
    try:
        yield
    finally:
        _TIMED_BY_CALLER.reset(token)


async def detect_speech(audio_input: AudioInput, audio: Optional[SpeechAudio] = None) -> SpeechDetection:
    """Where the speech is in *audio_input*; a scan that finds none has no segments.

    *audio* is the recording's shared decoding, when the caller has one. Audio longer than
    ``AUTOBOT_VAD_MAX_SECONDS`` is skipped before any work on it. Raises :class:`SpeechDetectionUnavailable`
    without the package, ``asyncio.TimeoutError`` after ``AUTOBOT_VAD_WAIT_SECONDS``, and ``ValueError`` or
    ``wave.Error`` for audio that cannot be read. The wait does not include the decoding, which the length limit
    bounds.
    """
    if _TIMED_BY_CALLER.get() or stated_seconds(audio_input) > env("AUTOBOT_VAD_MAX_SECONDS"):
        return SpeechDetection(SKIPPED)
    samples = await (audio or SpeechAudio(audio_input)).samples()
    if samples.size == 0:
        return SpeechDetection(RAN)
    scan = asyncio.get_running_loop().run_in_executor(_scanner, _scan, samples)
    return await asyncio.wait_for(scan, env("AUTOBOT_VAD_WAIT_SECONDS"))
