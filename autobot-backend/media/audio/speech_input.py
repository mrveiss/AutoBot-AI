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

import numpy as np

from autobot_shared.audio_params import STT_CHANNELS, STT_SAMPLE_RATE
from media.audio.container import claimed_extension, identify_file
from media.audio.decode import (
    MIN_WAV_RATE,
    UNDECODABLE_MESSAGE,
    NotPcmWavError,
    UndecodableAudioError,
    decode_audio_bytes,
)
from media.audio.ffmpeg_service import get_ffmpeg_service
from media.audio.input_length import wav_seconds
from media.audio.recording_energy import _with_matching_suffix
from media.audio.wav_reader import open_wav
from media.audio.work_dir import decode_work_dir


def _read_wav(path: str) -> np.ndarray:
    with open(path, "rb") as fh:
        return decode_audio_bytes(fh.read())


def _own_wav(path: str) -> np.ndarray | None:
    """The samples of a PCM WAV that states its length; None for anything the decoder has to read."""
    if not wav_seconds(path):  # no WAV, or a header that states no data: the decoder reads what is there
        return None
    try:
        with open_wav(path) as source:
            if source.getframerate() < MIN_WAV_RATE:
                return None
        return _read_wav(path)
    except NotPcmWavError:
        return None


def pcm_for_model(path: str) -> np.ndarray:
    """Mono float32 samples at the model's rate from the audio file at *path*. BLOCKING: call from a worker thread."""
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
        return _read_wav(wav_path)
