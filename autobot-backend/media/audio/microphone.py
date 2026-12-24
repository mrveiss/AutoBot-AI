# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Capture one phrase from this host's microphone; recognition is not done here (#23678).

``speech_recognition`` is used for its phrase detection only. Without it (or PyAudio), ``sounddevice`` waits for
sound and records a fixed window. Both BLOCK: call through ``asyncio.to_thread``.
"""

import io
import wave

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Recording window of the sounddevice path when the caller sets no phrase limit.
_DEFAULT_WINDOW_SECONDS = 5.0


class MicrophoneUnavailableError(RuntimeError):
    """No capture library, or no usable input device."""


class MicrophoneTimeoutError(RuntimeError):
    """No speech started within the timeout."""


def _capture_phrase(sr, timeout: float | None, phrase_time_limit: float | None) -> bytes:
    """Phrase-detected capture through the ``speech_recognition`` microphone."""
    recognizer = sr.Recognizer()
    with sr.Microphone() as source:
        recognizer.adjust_for_ambient_noise(source)
        logger.info("Listening for speech...")
        try:
            audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
        except sr.WaitTimeoutError as exc:
            raise MicrophoneTimeoutError("No speech detected within timeout") from exc
    return audio.get_wav_data()


def _pcm_to_wav(pcm: bytes) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(STT_SAMPLE_RATE)
        out.writeframes(pcm)
    return buffer.getvalue()


def _wait_for_onset(stream, timeout: float | None) -> np.ndarray:
    """The first block loud enough to be speech, with the block before it, so the onset is not clipped.

    Raises :class:`MicrophoneTimeoutError` after *timeout* seconds without one.
    """
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, SILENCE_RMS_THRESHOLD, peak_window_rms

    block = max(1, int(STT_SAMPLE_RATE * PEAK_WINDOW_MS / 1000))
    waited = 0
    previous = np.zeros((0, 1), dtype="int16")
    while True:
        data, _overflowed = stream.read(block)
        if peak_window_rms(data[:, 0] / 32768.0, STT_SAMPLE_RATE) >= SILENCE_RMS_THRESHOLD:
            return np.concatenate([previous, data])
        previous = data
        waited += block
        if timeout is not None and waited >= timeout * STT_SAMPLE_RATE:
            raise MicrophoneTimeoutError("No speech detected within timeout")


def _capture_window(timeout: float | None, seconds: float) -> bytes:
    """Wait up to *timeout* for sound, then record *seconds* of it through ``sounddevice``."""
    import sounddevice as sd

    with sd.InputStream(samplerate=STT_SAMPLE_RATE, channels=1, dtype="int16") as stream:
        first = _wait_for_onset(stream, timeout)
        rest, _overflowed = stream.read(max(1, int(seconds * STT_SAMPLE_RATE) - len(first)))
    return _pcm_to_wav(np.concatenate([first, rest]).tobytes())


def capture_phrase_wav(timeout: float | None = 5, phrase_time_limit: float | None = 5) -> bytes:
    """One spoken phrase as WAV bytes."""
    try:
        try:
            import speech_recognition as sr

            return _capture_phrase(sr, timeout, phrase_time_limit)
        except (ImportError, AttributeError) as exc:  # AttributeError: PyAudio is missing
            logger.info("Phrase capture unavailable (%s); recording a fixed window", exc)
        return _capture_window(timeout, phrase_time_limit or _DEFAULT_WINDOW_SECONDS)
    except MicrophoneTimeoutError:
        raise
    except Exception as exc:
        raise MicrophoneUnavailableError(f"Microphone capture failed: {exc}") from exc
