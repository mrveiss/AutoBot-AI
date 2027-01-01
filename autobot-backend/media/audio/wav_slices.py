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
from voice_processing.hallucination_filter import PEAK_WINDOW_MS, peak_window_rms

#: Level windows copied at once: what is held of a stretch, whatever its length (#23731).
_WINDOWS_PER_BLOCK = 100


def _copy_stretch(wav_path: str, start: float, end: float, target: str) -> float:
    """Copy *start* to *end* of *wav_path* into the WAV *target*, block by block; the peak RMS of what was copied."""
    peak = 0.0
    with open_wav(wav_path) as source:
        params = source.getparams()
        first = min(int(start * params.framerate), params.nframes)
        source.setpos(first)
        left = max(0, int(end * params.framerate) - first)
        block = max(1, int(params.framerate * PEAK_WINDOW_MS / 1000)) * _WINDOWS_PER_BLOCK  # whole level windows
        with wave.open(target, "wb") as out:
            out.setparams(params._replace(nframes=0))  # counted as written; the source's may not fit
            while left > 0 and (frames := source.readframes(min(block, left))):
                out.writeframes(frames)
                samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
                peak = max(peak, peak_window_rms(samples, params.framerate))
                left -= len(frames) // (params.nchannels * params.sampwidth)
    return peak


@contextlib.contextmanager
def turn_slice(wav_path: str, start: float, end: float, directory: str | None = None) -> Iterator[tuple[str, float]]:
    """``(path, peak_rms)`` of the audio between *start* and *end*, as a temporary WAV removed on exit.

    *directory* holds it; None is the system's temporary directory.
    """
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False, dir=directory) as handle:
        path = handle.name
    try:
        yield path, _copy_stretch(wav_path, start, end, path)
    finally:
        Path(path).unlink(missing_ok=True)
