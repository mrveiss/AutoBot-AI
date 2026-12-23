# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Decode a recording to the STT format and measure whether it holds any speech energy (#23678).

Knowledge ingest keeps an acoustic silence check on recordings of any realistic length.
``decode.decode_audio_bytes_async`` loads a whole upload into memory and refuses long audio, so this goes
through the same hardened ``FFmpegService`` into a file and reads the levels block by block.
"""

import asyncio
import os
import shutil
import wave
from dataclasses import dataclass

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from media.audio.decode import sniff_suffix
from media.audio.ffmpeg_service import ALLOWED_EXTENSIONS, get_ffmpeg_service

#: Level blocks read at once; a whole number of peak windows, so blocking does not move a window boundary.
_WINDOWS_PER_BLOCK = 100


class UnmeasurableAudioError(RuntimeError):
    """The recording could not be decoded or is too long, so it cannot be checked for silence."""


@dataclass(frozen=True)
class AudioEnergy:
    """Loudest short-window RMS of a recording, and its length."""

    peak_rms: float
    seconds: float


def _with_known_suffix(path: str, work_dir: str) -> str:
    """*path*, or a copy named for its container when the extension is missing or unknown."""
    if os.path.splitext(path)[1].lower() in ALLOWED_EXTENSIONS and not os.path.islink(path):
        return path
    with open(path, "rb") as fh:
        suffix = sniff_suffix(fh.read(16))
    copy = os.path.join(work_dir, f"source{suffix}")
    shutil.copyfile(path, copy)
    return copy


def _measure_wav(wav_path: str, max_seconds: float) -> AudioEnergy:
    """Peak window RMS of a mono 16-bit WAV, read in bounded blocks. BLOCKING."""
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, peak_window_rms

    with wave.open(wav_path, "rb") as wav:
        rate = wav.getframerate()
        seconds = wav.getnframes() / rate
        if seconds > max_seconds:
            raise UnmeasurableAudioError(f"Recording is longer than the {max_seconds:.0f}s limit")
        block = int(rate * PEAK_WINDOW_MS / 1000) * _WINDOWS_PER_BLOCK
        peak = 0.0
        while frames := wav.readframes(block):
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            peak = max(peak, peak_window_rms(samples, rate))
    return AudioEnergy(peak_rms=peak, seconds=seconds)


async def decode_and_measure(path: str, work_dir: str) -> tuple[str, AudioEnergy]:
    """Decode *path* into a 16 kHz mono WAV inside *work_dir*; returns that path and its energy.

    Raises :class:`UnmeasurableAudioError`: a caller must then not use any transcript of the recording.
    """
    max_seconds = float(env("AUTOBOT_KB_AUDIO_MAX_SECONDS"))
    wav_path = os.path.join(work_dir, "decoded.wav")
    try:
        source = await asyncio.to_thread(_with_known_suffix, path, work_dir)
        await get_ffmpeg_service().extract_audio(
            source, wav_path, sample_rate=STT_SAMPLE_RATE, max_duration=max_seconds + 1.0
        )
        return wav_path, await asyncio.to_thread(_measure_wav, wav_path, max_seconds)
    except (OSError, ValueError, RuntimeError, EOFError, wave.Error) as exc:
        if isinstance(exc, UnmeasurableAudioError):
            raise
        raise UnmeasurableAudioError(f"Could not decode the recording to check it for silence: {exc}") from exc
