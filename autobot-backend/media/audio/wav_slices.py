# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cut one stretch out of a PCM WAV into its own temporary file (#23662, #23678). All BLOCKING.

The shared home of the slicing that knowledge ingest and the transcriber both need.
"""

import contextlib
import tempfile
import wave
from pathlib import Path
from typing import Iterator

import numpy as np

from media.audio.wav_reader import open_wav
from voice_processing.hallucination_filter import peak_window_rms


def _read_frames(wav_path: str, start: float, end: float) -> tuple[object, bytes]:
    with open_wav(wav_path) as source:
        params = source.getparams()
        first = min(int(start * params.framerate), params.nframes)
        source.setpos(first)
        frames = source.readframes(max(0, int(end * params.framerate) - first))
    return params, frames


@contextlib.contextmanager
def turn_slice(wav_path: str, start: float, end: float) -> Iterator[tuple[str, float]]:
    """``(path, peak_rms)`` of the audio between *start* and *end*, as a temporary WAV removed on exit."""
    params, frames = _read_frames(wav_path, start, end)
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    rms = peak_window_rms(samples, params.framerate)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        path = handle.name
    try:
        with wave.open(path, "wb") as out:
            out.setparams(params._replace(nframes=0))  # counted as written; the source's may not fit
            out.writeframes(frames)
        yield path, rms
    finally:
        Path(path).unlink(missing_ok=True)
