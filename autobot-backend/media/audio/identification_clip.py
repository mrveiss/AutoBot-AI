# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stretch of a recording its language is identified from, and whether there is speech in it (#22302)."""

import io
import wave

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from media.audio.decode import NotPcmWavError, decode_audio_bytes
from media.audio.wav_reader import open_wav


def _decoded(params, frames: bytes) -> np.ndarray:
    """*frames* in the format of *params*, as mono float32 at the model's rate."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams(params._replace(nframes=0))  # counted as written; the source's may not fit
        out.writeframes(frames)
    return decode_audio_bytes(buffer.getvalue())


def _from_first_sound(source, params, count: int) -> bytes:
    """*count* frames starting at the first window above the silence floor; the first *count* when none is.

    Read in blocks of *count* frames, so a long recording is never held whole.
    """
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, SILENCE_RMS_THRESHOLD, window_rms

    size = params.nchannels * params.sampwidth
    frames = first = source.readframes(count)
    while frames:
        levels = window_rms(_decoded(params, frames), STT_SAMPLE_RATE, PEAK_WINDOW_MS)
        loud = np.flatnonzero(levels >= SILENCE_RMS_THRESHOLD)
        if loud.size:
            start = int(loud[0]) * int(params.framerate * PEAK_WINDOW_MS / 1000) * size
            rest = frames[start:]
            return rest + source.readframes(count - len(rest) // size)
        frames = source.readframes(count)
    return first


def leading_clip(path: str, seconds: float, skip_silence: bool = False) -> np.ndarray | None:
    """The first *seconds* of the PCM WAV at *path*, as mono float32 at the model's rate; None if unreadable.

    Only what is needed is read, so an hour-long recording is never decoded whole to pick its language.
    With *skip_silence* the clip starts at the first sound, however long the recording is silent before it.
    """
    try:
        with open_wav(path) as source:
            params = source.getparams()
            count = int(params.framerate * seconds)
            frames = _from_first_sound(source, params, count) if skip_silence else source.readframes(count)
        return _decoded(params, frames)
    except (wave.Error, EOFError, OSError, NotPcmWavError):
        return None


def without_speech(clip: np.ndarray) -> bool:
    """True when *clip* is below the silence floor, or the server's speech detector finds no speech in it. BLOCKING.

    Where the detector cannot run, only the silence floor is applied, and loud noise passes as sound.
    """
    from voice_processing.hallucination_filter import SILENCE_RMS_THRESHOLD, peak_window_rms
    from voice_processing.speech_detection import finds_no_speech

    return peak_window_rms(clip, STT_SAMPLE_RATE) < SILENCE_RMS_THRESHOLD or finds_no_speech(clip)
