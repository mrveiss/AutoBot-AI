# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Decode a recording to the STT format and measure how loud each short window of it is (#23678).

Knowledge ingest keeps an acoustic silence check on recordings of any realistic length.
A recording of any length goes through the hardened ``FFmpegService`` into a file, and its levels are read
block by block (#23731).
"""

import asyncio
import os
import shutil
import wave
from dataclasses import dataclass

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.logging_manager import get_logger
from media.audio.container import family, identify_file
from media.audio.disk_reserve import MediaLimitError, require_disk_reserve
from media.audio.ffmpeg_service import ALLOWED_EXTENSIONS, get_ffmpeg_service
from media.audio.wav_reader import open_wav

logger = get_logger(__name__)

#: Level blocks read at once; a whole number of windows, so blocking does not move a window boundary.
_WINDOWS_PER_BLOCK = 100


class UnmeasurableAudioError(RuntimeError):
    """The recording could not be decoded, so it cannot be checked for silence."""


@dataclass(frozen=True)
class AudioEnergy:
    """RMS of each consecutive window of a recording, the window length, and the recording length."""

    levels: np.ndarray
    window_seconds: float
    seconds: float

    @property
    def peak_rms(self) -> float:
        return float(self.levels.max()) if self.levels.size else 0.0


def _with_matching_suffix(path: str, work_dir: str) -> str:
    """*path*, or a copy named for its content: the content beats a wrong or missing extension."""
    suffix = os.path.splitext(path)[1].lower()
    known = suffix in ALLOWED_EXTENSIONS
    try:
        found = identify_file(path, path, lenient=True)  # a stored recording: keep what worked before
    except OSError:
        found = None  # the step that reads the audio reports it
    if found is None and not known:
        raise ValueError("Unrecognised audio container")
    # One demuxer covers several names (mp4/m4a/mov, webm/mkv), so those keep the caller's own.
    agrees = found is None or (known and family(suffix) == family(found))
    if agrees and not os.path.islink(path):
        return path
    copy = os.path.join(work_dir, f"source{suffix if agrees else found}")
    require_disk_reserve(work_dir, os.path.getsize(path))
    shutil.copyfile(path, copy)
    return copy


def measure_wav_levels(wav_path: str) -> AudioEnergy:
    """Window RMS levels of a mono 16-bit WAV, read in bounded blocks. BLOCKING."""
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, window_rms

    with open_wav(wav_path) as wav:
        rate = wav.getframerate()
        seconds = wav_duration_seconds(wav)
        window = max(1, int(rate * PEAK_WINDOW_MS / 1000))
        levels = [np.zeros(0)]
        while frames := wav.readframes(window * _WINDOWS_PER_BLOCK):
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            levels.append(window_rms(samples, rate, PEAK_WINDOW_MS))
    return AudioEnergy(levels=np.concatenate(levels), window_seconds=window / rate, seconds=seconds)


def measure_sample_levels(samples: np.ndarray, rate: int) -> AudioEnergy:
    """:func:`measure_wav_levels` for mono samples already in memory."""
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, window_rms

    window = max(1, int(rate * PEAK_WINDOW_MS / 1000))
    block = window * _WINDOWS_PER_BLOCK
    levels = [np.zeros(0)]
    for first in range(0, len(samples), block):
        levels.append(window_rms(samples[first : first + block], rate, PEAK_WINDOW_MS))
    return AudioEnergy(levels=np.concatenate(levels), window_seconds=window / rate, seconds=len(samples) / rate)


async def decode_and_measure(path: str, work_dir: str) -> tuple[str, AudioEnergy]:
    """Decode *path* into a 16 kHz mono WAV inside *work_dir*; returns that path and its levels.

    Raises :class:`UnmeasurableAudioError`: a caller must then not use any transcript of the recording. A decode
    that stalls stays a ``TimeoutError``, a full disk or too long a recording a ``MediaLimitError``.
    """
    wav_path = os.path.join(work_dir, "decoded.wav")
    try:
        source = await asyncio.to_thread(_with_matching_suffix, path, work_dir)
        await get_ffmpeg_service().extract_audio(source, wav_path, sample_rate=STT_SAMPLE_RATE)
        return wav_path, await asyncio.to_thread(measure_wav_levels, wav_path)
    except (TimeoutError, MediaLimitError):
        raise
    except (OSError, ValueError, RuntimeError, EOFError, wave.Error) as exc:
        logger.warning("Could not decode %s to check it for silence: %s", path, exc)
        raise UnmeasurableAudioError("Could not decode the recording to check it for silence") from exc
