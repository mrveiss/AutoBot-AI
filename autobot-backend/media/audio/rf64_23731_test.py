# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A decoded recording over 4 GB is RF64 and is read like any other (#23731).

The files are a few bytes long, or sparse: a header that states more than 4 GB over a hole.
"""

import asyncio
import contextlib
import io
import os
import struct
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest

from media.audio import decode, diarization_service, ffmpeg_service, pipeline, recording_energy
from media.audio.wav_reader import Rf64Reader, open_wav
from media.audio.wav_slices import turn_slice

_RATE = 16000
#: One second past what a RIFF header can count: mono 16-bit at 16 kHz.
_OVER_4GB = 2**32 + 2 * _RATE


def _rf64_header(data_bytes: int, channels: int = 1, rate: int = _RATE) -> bytes:
    ds64 = struct.pack("<QQQI", data_bytes + 72, data_bytes, data_bytes // (2 * channels), 0)
    fmt = struct.pack("<HHIIHH", 1, channels, rate, rate * channels * 2, channels * 2, 16)
    return (
        struct.pack("<4sI4s", b"RF64", 0xFFFFFFFF, b"WAVE")
        + struct.pack("<4sI", b"ds64", len(ds64))
        + ds64
        + struct.pack("<4sI", b"fmt ", len(fmt))
        + fmt
        + struct.pack("<4sI", b"data", 0xFFFFFFFF)
    )


def _rf64(path, samples: np.ndarray, channels: int = 1) -> str:
    frames = samples.astype("<i2").tobytes()
    path.write_bytes(_rf64_header(len(frames), channels) + frames)
    return str(path)


def _sparse_rf64(path, marker: np.ndarray, at_frame: int) -> str:
    """An RF64 file over 4 GB that takes no disk: a hole, with *marker* written at *at_frame*."""
    header = _rf64_header(_OVER_4GB)
    with open(path, "wb") as out:
        out.write(header)
        out.seek(len(header) + 2 * at_frame)
        out.write(marker.astype("<i2").tobytes())
        out.truncate(len(header) + _OVER_4GB)
    return str(path)


def test_an_rf64_file_is_read_like_a_wav(tmp_path):
    samples = np.arange(-500, 500, dtype=np.int16)
    path = _rf64(tmp_path / "a.wav", samples, channels=2)
    with open_wav(path) as wav:
        assert isinstance(wav, Rf64Reader)
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) == (2, 2, _RATE, 500)
        wav.setpos(10)
        assert wav.readframes(2) == samples[20:24].astype("<i2").tobytes()
        with pytest.raises(wave.Error):
            wav.setpos(501)


def test_a_header_that_states_too_much_gives_only_what_is_there():
    header = _rf64_header(2)
    stated = header[:28] + b"\xff" * 8 + header[36:]  # the 64-bit size of the samples
    with open_wav(io.BytesIO(stated + b"\x01\x02")) as wav:
        assert wav.getnframes() == 1
        assert wav.readframes(2**62) == b"\x01\x02"


def test_a_chunk_that_is_not_needed_is_skipped_unread():
    class _Counting(io.BytesIO):
        largest = 0

        def read(self, size=-1):
            data = super().read(size)
            _Counting.largest = max(_Counting.largest, len(data))
            return data

    header, junk = _rf64_header(4), 2**20 + 1
    data = header[:12] + struct.pack("<4sI", b"JUNK", junk) + bytes(junk + 1) + header[12:] + b"\x01\x02\x03\x04"
    with open_wav(_Counting(data)) as wav:
        assert wav.readframes(2) == b"\x01\x02\x03\x04"
    assert _Counting.largest < 100


def test_a_plain_wav_is_still_read_by_the_standard_library(tmp_path):
    with wave.open(str(tmp_path / "a.wav"), "wb") as out:
        out.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
        out.writeframes(bytes(32))
    with open_wav(str(tmp_path / "a.wav")) as wav:
        assert isinstance(wav, wave.Wave_read) and wav.getnframes() == 16


@pytest.mark.parametrize("data", [b"RF64", b"RF64\x00\x00\x00\x00WAVE", b"not a wav at all"])
def test_a_broken_header_raises_as_the_standard_library_does(data):
    with pytest.raises((wave.Error, EOFError)):
        open_wav(io.BytesIO(data))


def test_a_recording_over_4_gb_is_measured_and_cut_past_the_old_limit(tmp_path):
    marker = np.array([1000, -1000, 2000, -2000], dtype=np.int16)
    at = 2**31 + 100  # past byte 2**32 of the samples
    path = _sparse_rf64(tmp_path / "long.wav", marker, at)
    assert pipeline._wav_seconds(path) == pytest.approx(_OVER_4GB / 2 / _RATE)
    with turn_slice(path, at / _RATE, (at + 4) / _RATE) as (slice_path, _rms):
        with wave.open(slice_path, "rb") as cut:  # the slice is a plain WAV the stdlib reads
            assert cut.readframes(cut.getnframes()) == marker.astype("<i2").tobytes()
    assert len(pipeline._leading_clip(path, 1.0)) == _RATE


def test_an_rf64_upload_is_taken_as_a_wav():
    assert decode.sniff_suffix(_rf64_header(0)) == ".wav"


@pytest.mark.asyncio
async def test_a_decode_over_4_gb_is_asked_for_as_rf64_and_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    source, out = tmp_path / "in.wav", str(tmp_path / "out.wav")
    _rf64(source, np.zeros(4, dtype=np.int16))
    argv_seen = []

    async def spawn(*argv, **_kwargs):
        argv_seen.extend(argv)
        _sparse_rf64(out, np.array([1], dtype=np.int16), 0)
        return SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))

    with patch("asyncio.create_subprocess_exec", spawn):
        assert await ffmpeg_service.FFmpegService().extract_audio(str(source), out) == out
    assert argv_seen[argv_seen.index("-rf64") + 1] == "auto" and os.path.getsize(out) > 2**32


def test_the_levels_of_an_rf64_recording_are_measured(tmp_path):
    path = _rf64(tmp_path / "a.wav", np.full(_RATE, 16384, dtype=np.int16))
    energy = recording_energy.measure_wav_levels(path)
    assert energy.seconds == 1.0 and energy.levels.max() == pytest.approx(0.5)


def _is_file_backed(array) -> bool:
    """Whether *array* is a view, however indirect, of a memory-mapped file."""
    while array is not None and not isinstance(array, np.memmap):
        array = getattr(array, "base", None)
    return array is not None


@pytest.mark.parametrize("fails", [False, True], ids=["ends", "raises"])
def test_the_separation_waveform_is_a_file_removed_on_every_exit(tmp_path, monkeypatch, fails):
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    samples = np.arange(-8, 8, dtype=np.int16)
    path = _rf64(tmp_path / "a.wav", samples, channels=2)
    torch = SimpleNamespace(from_numpy=lambda array: array)
    monkeypatch.setattr(diarization_service, "lazy_torch", lambda: torch)
    with contextlib.suppress(RuntimeError):
        with diarization_service._audio_input(path) as audio:
            waveform = audio["waveform"]
            assert _is_file_backed(waveform) and waveform.flags.writeable
            np.testing.assert_allclose(waveform, samples.reshape(-1, 2).T / 32768.0)
            assert [name for _, _, names in os.walk(tmp_path / "work") for name in names].count("waveform.f32") == 1
            if fails:
                raise RuntimeError("the model failed or the run was cancelled")
    assert os.listdir(tmp_path / "work") == []


@pytest.mark.asyncio
async def test_a_short_rf64_upload_is_decoded_without_a_transcoder(tmp_path):
    path = tmp_path / "short.wav"
    _rf64(path, np.array([16384, -16384] * 800, dtype=np.int16))
    data = await asyncio.to_thread(path.read_bytes)
    transcoder = AsyncMock()

    with patch.object(decode, "_decode_to_wav", transcoder):
        async with decode.decoded_audio(data) as samples:
            assert samples.shape == (1600,) and samples[0] == 0.5 and samples[1] == -0.5

    transcoder.assert_not_awaited()
