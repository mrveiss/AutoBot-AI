# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Container detection for recordings: each signature, and content over a wrong extension (#23678)."""

from pathlib import Path

import pytest

from media.audio.decode import sniff_suffix
from media.audio.recording_energy import _with_matching_suffix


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
