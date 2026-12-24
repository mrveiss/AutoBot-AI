# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Container detection for recordings: each signature, and content over a wrong extension (#23678)."""

import asyncio
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from media.audio.decode import sniff_suffix
from media.audio.ffmpeg_service import FFmpegTimeoutError
from media.audio.recording_energy import (
    UnmeasurableAudioError,
    _measure_wav,
    _with_matching_suffix,
    decode_and_measure,
)


@pytest.mark.parametrize(
    ("head", "suffix"),
    [
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", ".wav"),
        (b"RIFF\x00\x00\x00\x00AVI LIST", ".avi"),
        (b"\xff\xf3\x90\x00", ".mp3"),
        (b"\xff\xf2\x90\x00", ".mp3"),
        (b"\xff\xfa\x90\x00", ".mp3"),
    ],
)
def test_the_signature_is_recognised(head, suffix):
    assert sniff_suffix(head) == suffix


def test_a_riff_file_that_is_neither_audio_nor_video_is_refused():
    with pytest.raises(ValueError):
        sniff_suffix(b"RIFF\x00\x00\x00\x00WEBPVP8 ")


@pytest.mark.parametrize(
    ("name", "head", "expected"),
    [
        ("talk.wav", b"ID3\x03", ".mp3"),
        ("talk.mp3", b"RIFF\x00\x00\x00\x00WAVE", ".wav"),
        ("talk.mp4", b"\x00\x00\x00\x20ftypisom", ".mp4"),
        ("talk.mkv", b"\x1a\x45\xdf\xa3", ".mkv"),
        ("talk.mp3", b"\xff\xf1\x50\x80", ".mp3"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xxfLaC", ".flac"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xx\xff\xfb\x90\x00", ".mp3"),
        ("talk.flac", b"ID3\x03\x00\x00\x00\x00\x00\x02xx\x00\x00", ".flac"),
    ],
)
def test_content_beats_a_wrong_extension_and_keeps_a_right_one(tmp_path, name, head, expected):
    source = tmp_path / name
    source.write_bytes(head)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    assert Path(_with_matching_suffix(str(source), str(work_dir))).suffix == expected


def test_a_window_setting_of_zero_measures_single_samples(tmp_path):
    path = str(tmp_path / "a.wav")
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x40" * 160)
    with patch("voice_processing.hallucination_filter.PEAK_WINDOW_MS", 0):
        energy = _measure_wav(path, 10.0)
    assert energy.window_seconds == 1 / 16000 and len(energy.levels) == 160


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (FFmpegTimeoutError("FFmpeg extraction timed out after 300s"), TimeoutError),
        (RuntimeError("FFmpeg extraction failed: bad data"), UnmeasurableAudioError),
    ],
)
async def test_a_decode_that_runs_out_of_time_is_not_blamed_on_the_recording(tmp_path, failure, expected):
    source = tmp_path / "a.wav"
    await asyncio.to_thread(source.write_bytes, b"RIFF\x00\x00\x00\x00WAVEfmt ")
    with patch("media.audio.recording_energy.get_ffmpeg_service") as service:
        service.return_value.extract_audio = AsyncMock(side_effect=failure)
        with pytest.raises(expected) as caught:
            await decode_and_measure(str(source), str(tmp_path))
    if expected is UnmeasurableAudioError:  # the message is stored and served: no paths or ffmpeg output
        assert str(caught.value) == "Could not decode the recording to check it for silence"
