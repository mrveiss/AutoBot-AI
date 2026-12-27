# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A long recording is read in blocks for separation and for its waveform (#23731)."""

import wave

import numpy as np

from media.audio import diarization_service
from transcriber.routes import recordings


def _wav(path, samples: np.ndarray, channels: int = 1) -> str:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(samples.astype("<i2").tobytes())
    return str(path)


def _reads(monkeypatch) -> list[int]:
    """The frame counts every read of a WAV asked for."""
    asked: list[int] = []
    original = wave.Wave_read.readframes

    def readframes(self, count):
        asked.append(count)
        return original(self, count)

    monkeypatch.setattr(wave.Wave_read, "readframes", readframes)
    return asked


def test_the_separation_samples_are_filled_block_by_block(tmp_path, monkeypatch):
    stereo = np.arange(-1000, 1000, dtype=np.int16)
    path = _wav(tmp_path / "two.wav", stereo, channels=2)
    asked = _reads(monkeypatch)
    monkeypatch.setattr(diarization_service, "_BLOCK_FRAMES", 300)

    with wave.open(path, "rb") as source:
        samples = diarization_service._float_samples(source, str(tmp_path / "waveform.f32"), source.getnframes())

    assert max(asked) == 300
    assert samples.dtype == np.float32
    np.testing.assert_allclose(samples, stereo.reshape(-1, 2).T.astype(np.float32) / 32768.0)


def test_the_waveform_is_measured_block_by_block(tmp_path, monkeypatch):
    samples = np.zeros(1000, dtype=np.int16)
    samples[50], samples[950] = 16384, -32768
    path = _wav(tmp_path / "one.wav", samples)
    asked = _reads(monkeypatch)
    monkeypatch.setattr(recordings, "_PEAK_BLOCK_FRAMES", 64)

    peaks = recordings._generate_waveform(path, 10)

    assert max(asked) == 64
    assert peaks == [0.5, 0, 0, 0, 0, 0, 0, 0, 0, 1.0]
