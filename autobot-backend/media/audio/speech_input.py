# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The samples a speech model is handed: all audio is decoded by the same limited process (#13615).

A model is given PCM only, never a path or a container. A PCM WAV is read here as it is; anything else is decoded
by :class:`~media.audio.ffmpeg_service.FFmpegService`. A file that is no known container and whose name claims no
type is refused; uploads are judged by content before they get here.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from autobot_shared.audio_params import STT_CHANNELS, STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from media.audio.container import claimed_extension, identify_file
from media.audio.decode import (
    MIN_WAV_RATE,
    UNDECODABLE_MESSAGE,
    NotPcmWavError,
    UndecodableAudioError,
    decode_audio_bytes,
)
from media.audio.disk_reserve import DecodingLimitError
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.input_length import wav_seconds
from media.audio.recording_energy import _with_matching_suffix
from media.audio.wav_reader import open_wav
from media.audio.work_dir import decode_work_dir

#: A WAV holding more bytes a second than 48 kHz stereo is reduced by the decoder before it is read into memory.
_MAX_OWN_BYTES_PER_SECOND = 192_000


@dataclass(frozen=True)
class WhisperTranscription:
    """What Whisper returned, before any caller-specific shaping (#17780).

    Deliberately NOT the result dict either caller returns: the two disagree on
    field names, on the confidence floor for empty text, and on whether a
    silence-hallucination filter applies. Those are real differences in what the
    two features promise, so they stay with the callers; only the inference is
    shared.
    """

    text: str
    language: str
    chunks: list


def read_wav(path: str) -> np.ndarray:
    """The whole of a PCM WAV as samples; for a file already known to be short."""
    with open(path, "rb") as fh:
        return decode_audio_bytes(fh.read())


def _whole_seconds() -> float:
    """Longest audio taken whole into memory; a longer file is heard piece by piece."""
    return float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))


def _own_wav(path: str) -> np.ndarray | None:
    """The samples of a short PCM WAV that states its length; None for anything the decoder has to read."""
    seconds = wav_seconds(path)  # None: no WAV, or a header that states no data
    if not seconds or seconds > _whole_seconds():
        return None
    if os.path.getsize(path) > _whole_seconds() * _MAX_OWN_BYTES_PER_SECOND:
        return None
    try:
        with open_wav(path) as source:
            if source.getframerate() < MIN_WAV_RATE:
                return None
        return read_wav(path)
    except NotPcmWavError:
        return None


def pcm_for_model(path: str, long: Callable[[str], Any] | None = None) -> Any:
    """Mono float32 samples at the model's rate from the audio file at *path*. BLOCKING: call from a worker thread.

    Audio too long to take whole is not returned: *long* is given the decoded WAV on disk and its answer is
    returned instead; without *long* such a file is refused with :class:`DecodingLimitError`.
    """
    samples = _own_wav(path)
    if samples is not None:
        return samples
    if identify_file(path, path) is None and not claimed_extension(path):  # a stored file keeps its name
        raise UndecodableAudioError(UNDECODABLE_MESSAGE)
    with decode_work_dir() as work_dir:
        source = os.path.abspath(_with_matching_suffix(path, work_dir))
        wav_path = os.path.join(work_dir, "speech.wav")
        asyncio.run(
            get_ffmpeg_service().extract_audio(source, wav_path, sample_rate=STT_SAMPLE_RATE, channels=STT_CHANNELS)
        )
        seconds = wav_seconds(wav_path)
        if seconds is None:  # of unknown length, so never taken whole
            raise UndecodableAudioError(UNDECODABLE_MESSAGE)
        if seconds <= _whole_seconds():
            return read_wav(wav_path)
        if long is None:
            raise DecodingLimitError("The recording is too long to be taken whole here.")
        return long(wav_path)
