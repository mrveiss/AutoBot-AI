# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23731: an upload's length decides whether a route answers it directly or hands it to the background run."""

import asyncio
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from media.audio import decode, long_upload
from media.audio.disk_reserve import DiskReserveError

_WEBM = b"\x1a\x45\xdf\xa3"


@pytest.fixture(scope="module")
def headerless_webm() -> bytes:
    """60 seconds of Opus written to a pipe, as a browser records it: the header states no length."""
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=60"]
    command += ["-c:a", "libopus", "-b:a", "96k", "-f", "webm", "pipe:1"]
    return subprocess.run(command, check=True, capture_output=True, timeout=120).stdout


@pytest.mark.asyncio
@pytest.mark.parametrize(("limit", "queued"), [("600", False), ("30", True)])
async def test_a_headerless_recording_is_measured_by_its_packets(monkeypatch, headerless_webm, limit, queued):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", limit)
    monkeypatch.setattr(long_upload, "may_exceed_clip_limit", lambda data: True)
    monkeypatch.setattr(long_upload, "decoded_audio", MagicMock(side_effect=AssertionError("decoded")))
    assert await long_upload.is_long_upload(headerless_webm) is queued


def _probes(monkeypatch, header, packets=None):
    def _mock(answer):
        return AsyncMock(side_effect=answer) if isinstance(answer, BaseException) else AsyncMock(return_value=answer)

    ffmpeg = SimpleNamespace(header_duration=_mock(header), packet_duration=_mock(packets))
    monkeypatch.setattr(long_upload, "may_exceed_clip_limit", lambda data: True)
    monkeypatch.setattr(long_upload, "get_ffmpeg_service", lambda: ffmpeg)
    return ffmpeg


@pytest.mark.asyncio
@pytest.mark.parametrize(("stated", "queued"), [(3600.0, True), (5.0, False)])
async def test_a_stated_length_is_taken_without_reading_the_packets(monkeypatch, stated, queued):
    ffmpeg = _probes(monkeypatch, stated)
    assert await long_upload.is_long_upload(_WEBM) is queued
    ffmpeg.packet_duration.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "packets"),
    [(None, None), (None, RuntimeError("unreadable")), (RuntimeError("unreadable"), None), (asyncio.TimeoutError(), 1)],
)
@pytest.mark.parametrize("queued", [False, True])
async def test_an_unmeasurable_file_is_queued_only_when_too_large(monkeypatch, header, packets, queued):
    _probes(monkeypatch, header, packets)
    monkeypatch.setattr(long_upload, "too_large_for_a_clip", lambda data: queued)
    assert await long_upload.is_long_upload(_WEBM) is queued


@pytest.mark.asyncio
async def test_a_full_disk_is_not_taken_for_an_unknown_length(monkeypatch):
    _probes(monkeypatch, None, DiskReserveError())
    with pytest.raises(DiskReserveError):
        await long_upload.is_long_upload(_WEBM)


def test_too_large_for_a_clip_is_judged_at_a_high_bitrate(monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "10")
    assert not decode.too_large_for_a_clip(bytes(10 * 320_000 // 8))
    assert decode.too_large_for_a_clip(bytes(10 * 320_000 // 8 + 1))
