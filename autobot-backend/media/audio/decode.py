# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Decode uploaded audio container bytes to the STT input format (#17778).

``POST /multimodal/audio`` hands the processor the *file's* bytes (WAV, webm, ...).
Reading those as raw float32 samples -- which ``VoiceProcessor`` did -- feeds the
container header and compressed payload to Whisper as if it were a waveform, so
the upload was transcribed as noise. This decodes to what the models expect:
mono float32 at ``STT_SAMPLE_RATE``.

PCM WAV (8/16/24/32-bit) is decoded here with the stdlib. Every other container --
including the webm/matroska a browser ``MediaRecorder`` produces -- is first
converted to a 16 kHz mono PCM WAV by the existing hardened
:class:`~media.audio.ffmpeg_service.FFmpegService`, then takes the same WAV path.

A short clip is returned as samples. A longer recording stays on disk and is transcribed piece by piece
(:mod:`media.audio.chunked_transcription`); it has no length limit (#23731).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import math
import os
import wave
from typing import AsyncIterator

import numpy as np

from autobot_shared.audio_params import STT_CHANNELS, STT_SAMPLE_RATE
from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.container import identify_bytes
from media.audio.disk_reserve import DecodingStalledError, MediaLimitError, require_disk_reserve
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.wav_reader import open_wav
from media.audio.work_dir import decode_work_dir

logger = get_logger(__name__)

#: What the caller is told when bytes cannot be decoded -- never a raw library message.
UNDECODABLE_MESSAGE = "Unsupported or unreadable audio format"

#: Opus' lowest rate: a container is only taken for a short clip when it would be one even at this rate. Decoding a
#: clip once too often is cheap. A rarer codec, or long silence, can go lower; such a small file is taken whole.
_LOWEST_OPUS_BITS_PER_SECOND = 6000

#: Above the top rate of the usual lossy codecs: a file over the clip limit even at this rate is not a clip.
_HIGHEST_USUAL_BITS_PER_SECOND = 320_000

_INT_DTYPES = {1: (np.uint8, 128.0, 128.0), 2: (np.int16, 0.0, 32768.0), 4: (np.int32, 0.0, 2147483648.0)}


#: The rates a WAV is read at directly; a WAV with an unusual rate is left to the decoder.
MIN_WAV_RATE = 4000
MAX_WAV_RATE = 384_000


class UndecodableAudioError(ValueError):
    """The bytes are not audio that can be decoded."""


class NotPcmWavError(ValueError):
    """The bytes are not a PCM WAV this module decodes itself; they need transcoding."""


def decode_audio_bytes(data: bytes, target_rate: int = STT_SAMPLE_RATE) -> np.ndarray:
    """Decode PCM WAV *data*, RIFF or RF64, to mono float32 at *target_rate* (synchronous).

    Raises :class:`NotPcmWavError` for anything else; use
    :func:`decoded_audio` to accept any container.
    """
    try:
        with open_wav(io.BytesIO(data)) as wav:
            channels, width, rate = wav.getnchannels(), wav.getsampwidth(), wav.getframerate()
            raw = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise NotPcmWavError(UNDECODABLE_MESSAGE) from exc
    if not 0 < rate <= MAX_WAV_RATE or channels <= 0 or width not in (1, 2, 3, 4):
        raise NotPcmWavError(UNDECODABLE_MESSAGE)
    samples = _to_float(raw[: len(raw) - len(raw) % (width * channels)], width)
    return _resample(samples.reshape(-1, channels).mean(axis=1), rate, target_rate).astype(np.float32)


def _pcm_wav_seconds(data: bytes) -> float | None:
    """Seconds a PCM WAV header states and the bytes really hold; None when not one, or it states none."""
    try:
        with open_wav(io.BytesIO(data)) as wav:
            if wav.getsampwidth() not in (1, 2, 3, 4) or wav.getframerate() > MAX_WAV_RATE:
                return None
            return wav_duration_seconds(wav, file_bytes=len(data)) or None
    except (wave.Error, EOFError):
        return None


def refuse_low_rate(data: bytes) -> None:
    """Raise :class:`UndecodableAudioError` for a WAV below ``MIN_WAV_RATE``, before any sample of it is converted."""
    try:
        with open_wav(io.BytesIO(data)) as wav:
            rate = wav.getframerate()
    except (wave.Error, EOFError):
        return  # unreadable: decoding it raises, with the reason
    if rate < MIN_WAV_RATE:
        raise UndecodableAudioError(f"WAV sample rate {rate} Hz is below the lowest supported one, {MIN_WAV_RATE} Hz")


def may_exceed_clip_limit(data: bytes) -> bool:
    """False when *data* is taken to be a short clip: by its WAV header, else by its size at Opus' lowest rate."""
    seconds = _pcm_wav_seconds(data)
    if seconds is None:
        seconds = len(data) * 8 / _LOWEST_OPUS_BITS_PER_SECOND
    return seconds > float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))


def too_large_for_a_clip(data: bytes) -> bool:
    """True when *data* holds more than the clip limit even at a high bitrate; for audio of unknown length."""
    return len(data) * 8 / _HIGHEST_USUAL_BITS_PER_SECOND > float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))


@contextlib.asynccontextmanager
async def decoded_audio(data: bytes, target_rate: int = STT_SAMPLE_RATE) -> AsyncIterator[np.ndarray | str]:
    """*data* (any supported container) as samples for a short clip, else as the path of a WAV on disk.

    Short means at most ``AUTOBOT_AUDIO_DECODE_MAX_SECONDS``. The WAV (mono 16-bit at *target_rate*) is removed
    on exit. Raises :class:`UndecodableAudioError`, or ``MediaLimitError`` for a full disk, too long a
    recording or a decoder that stalls.
    """
    limit = float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))
    stated = _pcm_wav_seconds(data)
    if stated is not None and stated <= limit:
        yield await asyncio.to_thread(decode_audio_bytes, data, target_rate)
        return
    with decode_work_dir() as work_dir:
        wav_path = await _decode_to_wav(data, work_dir, target_rate)
        with open_wav(wav_path) as wav:
            seconds = wav_duration_seconds(wav, file_bytes=os.path.getsize(wav_path))
        if seconds > limit:
            yield wav_path
        else:
            yield await asyncio.to_thread(_read_clip, wav_path, target_rate)


def _read_clip(wav_path: str, target_rate: int) -> np.ndarray:
    with open(wav_path, "rb") as fh:
        return decode_audio_bytes(fh.read(), target_rate)


def _write_source(path: str, data: bytes) -> None:
    require_disk_reserve(os.path.dirname(path), len(data))
    with open(path, "wb") as fh:
        fh.write(data)


async def _decode_to_wav(data: bytes, work_dir: str, target_rate: int) -> str:
    """ffmpeg -> mono PCM WAV inside *work_dir*; :class:`UndecodableAudioError` for audio it cannot decode."""
    suffix = sniff_suffix(data)
    source, wav_path = os.path.join(work_dir, f"upload{suffix}"), os.path.join(work_dir, "decoded.wav")
    try:
        await asyncio.to_thread(_write_source, source, data)
        await get_ffmpeg_service().extract_audio(source, wav_path, sample_rate=target_rate, channels=STT_CHANNELS)
        if not os.path.exists(wav_path):
            raise RuntimeError("ffmpeg wrote no audio")
    except MediaLimitError:
        raise
    except asyncio.TimeoutError as exc:
        logger.warning("Audio transcode stalled (%s): %s", suffix, exc)
        raise DecodingStalledError() from None
    except (RuntimeError, OSError, ValueError) as exc:
        logger.warning("Audio transcode failed (%s): %s", suffix, exc, exc_info=True)
        raise UndecodableAudioError(UNDECODABLE_MESSAGE) from None
    return wav_path


def sniff_suffix(data: bytes) -> str:
    """Temp-file suffix for the container *data* appears to be; ``ValueError`` if unknown."""
    found = identify_bytes(data, lenient=True)  # an upload was judged where it came in, an MP3 also by its name
    found = found or identify_bytes(data, "upload.mp3")
    if found is None:
        raise UndecodableAudioError(UNDECODABLE_MESSAGE)
    return found


def _to_float(raw: bytes, width: int) -> np.ndarray:
    """Interleaved PCM bytes -> float64 samples in [-1, 1)."""
    if width == 3:  # no numpy 24-bit dtype: assemble little-endian, sign-extend
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        value = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        return ((value ^ 0x800000) - 0x800000) / 8388608.0
    dtype, offset, scale = _INT_DTYPES[width]
    return (np.frombuffer(raw, dtype=dtype).astype(np.float64) - offset) / scale


def _resample(samples: np.ndarray, source_rate: int, target_rate: int) -> np.ndarray:
    """Polyphase resample (anti-aliased); a no-op when the rates already match."""
    if source_rate == target_rate or samples.size == 0:
        return samples
    from scipy.signal import resample_poly

    divisor = math.gcd(source_rate, target_rate)
    return resample_poly(samples, target_rate // divisor, source_rate // divisor)
