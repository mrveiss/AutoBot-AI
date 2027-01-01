# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the speech is in a piece of audio, found on the server with Silero VAD (#16807).

The model ships inside the ``silero-vad`` package (MIT, version in ``constraints/shared.txt``), so nothing is
downloaded at run time. It only times speech: which provider transcribes is not decided here, and audio never
leaves the host.

Scans run one at a time on a thread of their own, so a caller that waits holds no thread of the default pool.
"""

import asyncio
import contextlib
import io
import wave
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.env_utils import env_unit_interval
from autobot_shared.ssot_constants import VoiceRecognitionConfig
from media.audio.decode import decode_audio_bytes
from media.audio.wav_reader import open_wav
from voice_processing.models import AudioInput

#: Speech probability at or above which the model calls a frame speech.
SPEECH_THRESHOLD = env_unit_interval("AUTOBOT_VAD_SPEECH_THRESHOLD", 0.5)

_WAV_MAGIC = (b"RIFF", b"RF64")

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


def wav_bytes(audio_input: AudioInput) -> bytes:
    """*audio_input* as a WAV file: a WAV upload as it is, otherwise PCM bytes or float samples."""
    data = audio_input.audio_data
    if isinstance(data, bytes) and data[:4] in _WAV_MAGIC:
        return data
    channels, width = 1, 2
    if isinstance(data, np.ndarray):
        if not np.issubdtype(data.dtype, np.floating) or not np.isfinite(data).all():
            raise ValueError("Audio samples must be finite floating point numbers")
        channels = data.shape[1] if data.ndim == 2 else 1
        data = (np.clip(data, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    elif isinstance(data, bytes):
        channels = max(1, audio_input.channels)
        width = audio_input.metadata.get("sample_width", 2)
    else:
        raise ValueError(f"Unsupported audio data type: {type(data)}")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(audio_input.sample_rate)
        out.writeframes(data)
    return buffer.getvalue()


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


def _over_the_scan_limit(data: bytes) -> bool:
    """Whether the WAV *data* is longer than ``AUTOBOT_VAD_MAX_SECONDS``, read from its header."""
    try:
        with open_wav(io.BytesIO(data)) as wav:
            return wav_duration_seconds(wav, file_bytes=len(data)) > env("AUTOBOT_VAD_MAX_SECONDS")
    except (wave.Error, EOFError):
        return False  # unreadable: decoding it raises, with the reason


def _scan(audio_input: AudioInput) -> SpeechDetection:
    """Decode *audio_input* and find its speech, in seconds. BLOCKING; runs on the scanner thread."""
    if len(audio_input.audio_data) == 0:
        return SpeechDetection(RAN)
    data = wav_bytes(audio_input)
    if _over_the_scan_limit(data):
        return SpeechDetection(SKIPPED)
    samples = np.ascontiguousarray(decode_audio_bytes(data), dtype=np.float32)
    if samples.size == 0:
        return SpeechDetection(RAN)
    segments = [
        {
            "start_time": found["start"] / STT_SAMPLE_RATE,
            "end_time": found["end"] / STT_SAMPLE_RATE,
            "type": "speech",
        }
        for found in _speech_timestamps(samples)
    ]
    return SpeechDetection(RAN, segments)


@contextlib.contextmanager
def timed_by_caller() -> Iterator[None]:
    """Within the block, :func:`detect_speech` answers :data:`SKIPPED`: the caller scans this audio itself."""
    token = _TIMED_BY_CALLER.set(True)
    try:
        yield
    finally:
        _TIMED_BY_CALLER.reset(token)


async def detect_speech(audio_input: AudioInput) -> SpeechDetection:
    """Where the speech is in *audio_input*; a scan that finds none has no segments.

    Raises :class:`SpeechDetectionUnavailable` without the package, and ``ValueError`` or ``wave.Error`` for audio
    that cannot be read.
    """
    if _TIMED_BY_CALLER.get():
        return SpeechDetection(SKIPPED)
    return await asyncio.get_running_loop().run_in_executor(_scanner, _scan, audio_input)
