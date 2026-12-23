# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Capture one phrase from this host's microphone; recognition is not done here (#23678).

``speech_recognition`` is used for its phrase detection only. Without it (or PyAudio), ``sounddevice`` records a
fixed window. Both BLOCK: call through ``asyncio.to_thread``.
"""

import io
import wave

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


def _capture_window(seconds: float) -> bytes:
    """A fixed *seconds*-long recording through ``sounddevice``; silence counts as a timeout."""
    import sounddevice as sd

    from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD, peak_window_rms

    samples = sd.rec(int(seconds * STT_SAMPLE_RATE), samplerate=STT_SAMPLE_RATE, channels=1, dtype="int16")
    sd.wait()
    if peak_window_rms(samples[:, 0] / 32768.0, STT_SAMPLE_RATE) < SILENCE_RMS_THRESHOLD:
        raise MicrophoneTimeoutError("No speech detected within timeout")
    return _pcm_to_wav(samples.tobytes())


def capture_phrase_wav(timeout: float | None = 5, phrase_time_limit: float | None = 5) -> bytes:
    """One spoken phrase as WAV bytes."""
    try:
        try:
            import speech_recognition as sr

            return _capture_phrase(sr, timeout, phrase_time_limit)
        except (ImportError, AttributeError) as exc:  # AttributeError: PyAudio is missing
            logger.info("Phrase capture unavailable (%s); recording a fixed window", exc)
        return _capture_window(phrase_time_limit or _DEFAULT_WINDOW_SECONDS)
    except MicrophoneTimeoutError:
        raise
    except Exception as exc:
        raise MicrophoneUnavailableError(f"Microphone capture failed: {exc}") from exc
