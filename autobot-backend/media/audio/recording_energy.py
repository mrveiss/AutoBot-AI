# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Decode a recording to the STT format and measure how loud each short window of it is (#23678).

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
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.decode import sniff_suffix
from media.audio.ffmpeg_service import ALLOWED_EXTENSIONS, EXTENSION_TO_FORMAT, get_ffmpeg_service

logger = get_logger(__name__)

#: Level blocks read at once; a whole number of windows, so blocking does not move a window boundary.
_WINDOWS_PER_BLOCK = 100


class UnmeasurableAudioError(RuntimeError):
    """The recording could not be decoded or is too long, so it cannot be checked for silence."""


@dataclass(frozen=True)
class AudioEnergy:
    """RMS of each consecutive window of a recording, the window length, and the recording length."""

    levels: np.ndarray
    window_seconds: float
    seconds: float

    @property
    def peak_rms(self) -> float:
        return float(self.levels.max()) if self.levels.size else 0.0


#: Containers that are commonly prefixed with an ID3v2 tag.
_ID3_CARRIERS = frozenset({".mp3", ".flac"})


def _id3_length(head: bytes) -> int:
    """Bytes the ID3v2 tag at the start of *head* occupies: header, synchsafe size, optional footer."""
    size = 0
    for byte in head[6:10]:
        size = (size << 7) | (byte & 0x7F)
    return 10 + size + (10 if head[5] & 0x10 else 0)


def _sniffed(head: bytes) -> str | None:
    try:
        return sniff_suffix(head)
    except ValueError:
        return None


def _content_suffix(path: str, suffix: str) -> str | None:
    """Suffix of the container the bytes of *path* are, or None to leave *suffix* to decide."""
    with open(path, "rb") as fh:
        head = fh.read(16)
        if head[:3] != b"ID3" or len(head) < 10:
            return _sniffed(head)
        fh.seek(_id3_length(head))
        inner = _sniffed(fh.read(16))
    if inner:
        return inner
    return None if suffix in _ID3_CARRIERS else ".mp3"


def _with_matching_suffix(path: str, work_dir: str) -> str:
    """*path*, or a copy named for its content: the content beats a wrong or missing extension."""
    suffix = os.path.splitext(path)[1].lower()
    known = suffix in ALLOWED_EXTENSIONS
    found = _content_suffix(path, suffix)
    if found is None and not known:
        raise ValueError("Unrecognised audio container")
    # One demuxer covers several names (mp4/m4a/mov, webm/mkv), so those keep the caller's own.
    agrees = found is None or (known and _family(suffix) == _family(found))
    if agrees and not os.path.islink(path):
        return path
    copy = os.path.join(work_dir, f"source{suffix if agrees else found}")
    shutil.copyfile(path, copy)
    return copy


def _family(suffix: str) -> str:
    name = EXTENSION_TO_FORMAT.get(suffix, suffix)
    return {"m4a": "mp4", "mov": "mp4", "matroska": "webm"}.get(name, name)


def _measure_wav(wav_path: str, max_seconds: float) -> AudioEnergy:
    """Window RMS levels of a mono 16-bit WAV, read in bounded blocks. BLOCKING."""
    from voice_processing.hallucination_filter import PEAK_WINDOW_MS, window_rms

    with wave.open(wav_path, "rb") as wav:
        rate = wav.getframerate()
        seconds = wav_duration_seconds(wav)
        if seconds > max_seconds:
            raise UnmeasurableAudioError(f"Recording is longer than the {max_seconds:.0f}s limit")
        window = max(1, int(rate * PEAK_WINDOW_MS / 1000))
        levels = [np.zeros(0)]
        while frames := wav.readframes(window * _WINDOWS_PER_BLOCK):
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            levels.append(window_rms(samples, rate, PEAK_WINDOW_MS))
    return AudioEnergy(levels=np.concatenate(levels), window_seconds=window / rate, seconds=seconds)


async def decode_and_measure(path: str, work_dir: str) -> tuple[str, AudioEnergy]:
    """Decode *path* into a 16 kHz mono WAV inside *work_dir*; returns that path and its levels.

    Raises :class:`UnmeasurableAudioError`: a caller must then not use any transcript of the recording. A decode
    that runs out of time stays a ``TimeoutError``: it says nothing about the recording.
    """
    max_seconds = float(env("AUTOBOT_KB_AUDIO_MAX_SECONDS"))
    wav_path = os.path.join(work_dir, "decoded.wav")
    try:
        source = await asyncio.to_thread(_with_matching_suffix, path, work_dir)
        await get_ffmpeg_service().extract_audio(
            source, wav_path, sample_rate=STT_SAMPLE_RATE, max_duration=max_seconds + 1.0
        )
        return wav_path, await asyncio.to_thread(_measure_wav, wav_path, max_seconds)
    except (TimeoutError, UnmeasurableAudioError):
        raise
    except (OSError, ValueError, RuntimeError, EOFError, wave.Error) as exc:
        logger.warning("Could not decode %s to check it for silence: %s", path, exc)
        raise UnmeasurableAudioError("Could not decode the recording to check it for silence") from exc
