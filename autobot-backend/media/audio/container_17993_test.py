# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A media file is what its content says, by one table that every reader of containers uses (#17993)."""

import pytest

from autobot_shared.ssot_constants import SecurityConstants
from media.audio import container
from media.audio.decode import sniff_suffix
from media.audio.ffmpeg_service import demuxer_for
from media.video.pipeline import VideoPipeline

_WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "
_MKV = b"\x1a\x45\xdf\xa3" + b"\x00" * 12
_OGG = b"OggS" + b"\x00" * 12
_MP4 = b"\x00\x00\x00\x20ftypisom" + b"\x00" * 4
_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 12
_TAG = b"ID3\x03\x00\x00\x00\x00\x00\x02xx"
_FRAMES = (b"\xff\xfb\x90\x00" + b"\x00" * 413) * 2  # 128 kbit/s at 44.1 kHz: 417 bytes each
_LAYER_II = b"\xff\xfd\x80\x00" + b"\x00" * 413  # 128 kbit/s at 44.1 kHz

#: (name, content): every allowed extension with content it may hold.
_ACCEPTED = [
    ("a.wav", _WAV),
    ("a.wav", b"RF64\xff\xff\xff\xffWAVEds64"),
    ("a.wav", b"BW64\xff\xff\xff\xffWAVEds64"),
    ("a.mp3", _FRAME),
    ("a.mp3", _TAG + _FRAME),
    ("a.mp3", _TAG + b"\x00" * 64 + _FRAMES),  # padding between the tag and the stream
    (
        "a.mp3",
        _TAG + b"\x00" * 64 + _FRAMES.replace(b"\x00" * 8, b"\x00" * 4 + b"fLaC", 1),
    ),  # those letters inside a frame
    ("a.mp3", b"\x00" * 300 + _FRAMES),  # junk ahead of the first frame
    ("a.mp3", b"APETAGEX" + b"\x00" * 24 + _FRAMES),
    ("a.mp3", _FRAMES[100:] + _FRAMES),  # a file cut in the middle of a frame
    ("a.mp3", _LAYER_II * 2),
    ("a.mp4", _MP4),
    ("a.m4a", _MP4),
    ("a.mov", _MP4),
    ("a.mov", b"\x00\x00\x00\x08wide" + b"\x00" * 8),
    ("a.ogg", _OGG),
    ("a.flac", b"fLaC" + b"\x00" * 12),
    ("a.flac", _TAG + b"fLaC" + b"\x00" * 12),
    ("a.flac", _TAG + b"\x00" * 64 + b"fLaC" + b"\x00" * 12),
    ("a.webm", _MKV),
    ("a.mkv", _MKV),
    ("a.avi", b"RIFF\x24\x00\x00\x00AVI LIST"),
]


@pytest.mark.parametrize(("name", "content"), _ACCEPTED)
def test_each_allowed_container_is_accepted(name, content):
    container.require_bytes_match(content, name)


def test_every_allowed_extension_has_an_accepting_case():
    assert {name[name.index(".") :] for name, _ in _ACCEPTED} == SecurityConstants.ALLOWED_AUDIO_EXTENSIONS


def test_a_renamed_file_is_refused_and_both_types_are_named():
    with pytest.raises(container.ContainerMismatchError) as refused:
        container.require_bytes_match(_OGG, "talk.wav")
    assert "WAV" in str(refused.value) and "OGG" in str(refused.value)


@pytest.mark.parametrize(
    "content",
    [
        b"MZ\x90\x00" + b"\x00" * 12,
        b"#EXTM3U\n#EXT-X-VERSION:3\n",
        b"RIFF\x00\x00\x00\x00WEBPVP8 ",
        b"\xff\xf1\x50\x80",
        b"",
    ],
)
def test_content_that_is_no_allowed_container_is_refused(content):
    with pytest.raises(container.ContainerMismatchError):
        container.require_bytes_match(content, "talk.mp3")


def test_a_long_tag_is_skipped_by_seeking_not_by_reading_the_file(tmp_path):
    path = tmp_path / "a.mp3"
    path.write_bytes(b"ID3\x04\x00\x00\x00\x40\x00\x00" + b"\x00" * (1 << 20) + b"fLaC")
    assert container.identify_file(path) == ".flac"


@pytest.mark.parametrize(("name", "content"), [case for case in _ACCEPTED if case[0] == "a.mp3"])
def test_an_mp3_accepted_by_its_name_is_known_to_a_step_that_sees_no_name(name, content):
    container.require_bytes_match(content, name)
    assert sniff_suffix(content) == ".mp3"


@pytest.mark.parametrize("content", [_WAV, _TAG + _FRAME], ids=["wav", "mp3"])
def test_audio_sent_with_a_video_type_is_not_reported_as_that_video(content):
    assert VideoPipeline()._detect_format(content, "video/x-msvideo") == "unknown"


@pytest.mark.parametrize(("content", "video_format"), [(_MP4, "mp4"), (_MKV, "mkv"), (_OGG, "ogv")])
def test_the_video_pipeline_and_the_decoder_read_the_same_table(monkeypatch, content, video_format):
    assert VideoPipeline()._detect_format(content, "") == video_format
    assert sniff_suffix(content) == container.identify_bytes(content)
    monkeypatch.setattr(container, "_SIGNATURES", ())  # without the one table neither knows any of them
    assert container.identify_bytes(content) is None
    assert VideoPipeline()._detect_format(content, "") != video_format


@pytest.mark.parametrize(
    ("name", "content", "demuxer"),
    [("a.wav", _OGG, "ogg"), ("a.mp4", _MKV, "webm"), ("a.mkv", _WAV, "wav"), ("old.wav", b"\x00" * 16, "wav")],
)
def test_the_demuxer_follows_the_content_and_the_name_only_when_the_content_is_unknown(
    tmp_path, name, content, demuxer
):
    path = tmp_path / name
    path.write_bytes(content)
    assert demuxer_for(str(path)) == demuxer


@pytest.mark.parametrize(
    "content",
    [
        _TAG + b"MZ\x90\x00" * 8,  # a tag in front of something else
        _TAG,  # nothing behind the tag
        b"ID3\x04\x00\x00\x00\x7f\x7f\x7f" + _FRAMES,  # a tag that claims to run past the end
    ],
)
def test_an_id3_tag_alone_admits_nothing(content):
    with pytest.raises(container.ContainerMismatchError):
        container.require_bytes_match(content, "talk.mp3")


def test_frames_are_looked_for_only_in_a_file_that_claims_to_be_mp3():
    with pytest.raises(container.ContainerMismatchError):
        container.require_bytes_match(b"\x00" * 300 + _FRAMES, "talk.wav")
    assert container.identify_bytes(b"\x00" * 300 + _FRAMES, "talk.mp3") == ".mp3"
    assert container.identify_bytes(b"\x00" * 300_000 + _FRAMES, "talk.mp3") is None  # past the window


@pytest.mark.parametrize("lead", [b"\x00" * 64, _TAG + b"\x00" * 64], ids=["bare", "behind a tag"])
def test_padding_of_sync_bytes_does_not_use_up_the_headers_tried(lead):
    padded = lead + b"\xff" * (container._MAX_CANDIDATES * 2) + _FRAMES
    assert container.identify_bytes(padded, "talk.mp3") == ".mp3"
