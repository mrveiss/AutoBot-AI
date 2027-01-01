# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One reading of a recording's samples, for the recognisers and for speech detection alike (#16807).

Both get mono samples at ``STT_SAMPLE_RATE`` from :func:`speech_samples`, so the words and their times describe the
same audio, and neither takes a WAV header or a second channel for sound.
"""

import asyncio
import io
import wave
from typing import Optional

import numpy as np

from autobot_shared.audio_wav import wav_duration_seconds
from media.audio.decode import MIN_WAV_RATE, decode_audio_bytes
from media.audio.wav_reader import open_wav
from voice_processing.models import AudioInput

_WAV_MAGIC = (b"RIFF", b"RF64")

#: The length of a WAV that is a header and nothing else.
BARE_WAV_HEADER_BYTES = 44


class UnstatedLengthError(ValueError):
    """A WAV whose header states no audio although bytes follow it, as a streaming placeholder does."""


def _is_wav(data) -> bool:
    return isinstance(data, bytes) and data[:4] in _WAV_MAGIC


def wav_bytes(audio_input: AudioInput) -> bytes:
    """*audio_input* as a WAV file: a WAV upload as it is, otherwise PCM bytes or float samples."""
    data = audio_input.audio_data
    if _is_wav(data):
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


def stated_seconds(audio_input: AudioInput) -> float:
    """The length of *audio_input*, known before any conversion; 0.0 when it cannot be told without decoding."""
    data, rate = audio_input.audio_data, audio_input.sample_rate
    if _is_wav(data):
        try:
            with open_wav(io.BytesIO(data)) as wav:
                return wav_duration_seconds(wav, file_bytes=len(data))
        except (wave.Error, EOFError):
            return 0.0  # unreadable: decoding it raises, with the reason
    if rate <= 0:
        return 0.0
    if isinstance(data, np.ndarray):
        return len(data) / rate
    if isinstance(data, bytes):
        frame = max(1, audio_input.channels) * audio_input.metadata.get("sample_width", 2)
        return len(data) / (frame * rate)
    return 0.0


def _refuse_low_rate(data: bytes) -> None:
    """Raise ``ValueError`` for a WAV below the lowest supported rate, before any sample of it is converted."""
    try:
        with open_wav(io.BytesIO(data)) as wav:
            rate = wav.getframerate()
    except (wave.Error, EOFError):
        return  # unreadable: decoding it raises, with the reason
    if rate < MIN_WAV_RATE:
        raise ValueError(f"WAV sample rate {rate} Hz is below the lowest supported one, {MIN_WAV_RATE} Hz")


def speech_samples(audio_input: AudioInput) -> np.ndarray:
    """*audio_input* as mono float32 at ``STT_SAMPLE_RATE``. BLOCKING.

    Raises ``ValueError`` (or ``wave.Error``) for audio that cannot be read, or whose rate is below ``MIN_WAV_RATE``.
    """
    if len(audio_input.audio_data) == 0:
        return np.zeros(0, dtype=np.float32)
    data = wav_bytes(audio_input)
    _refuse_low_rate(data)
    samples = np.ascontiguousarray(decode_audio_bytes(data), dtype=np.float32)
    if samples.size == 0 and _is_wav(audio_input.audio_data) and len(data) > BARE_WAV_HEADER_BYTES:
        raise UnstatedLengthError("WAV header states no audio length")
    return samples


class SpeechAudio:
    """The samples of one recording, decoded off the event loop when first asked for, then shared."""

    def __init__(self, audio_input: AudioInput):
        self._audio_input = audio_input
        self._samples: Optional[np.ndarray] = None
        self._lock = asyncio.Lock()

    async def samples(self) -> np.ndarray:
        """:func:`speech_samples` of the recording."""
        async with self._lock:
            if self._samples is None:
                self._samples = await asyncio.to_thread(speech_samples, self._audio_input)
        return self._samples
