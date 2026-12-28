# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bounds on the upload decode path: cancel and stall kill ffmpeg, caps on upload bytes (#17778, #23731)."""

import asyncio
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from media.audio.ffmpeg_service import FFmpegService, _communicate_bounded
from media.audio.upload_limits import read_capped_audio


class _HangingProcess:
    """An ffmpeg stand-in whose communicate() never finishes."""

    def __init__(self):
        self.returncode = None
        self.killed = False
        self.reaped = False

    async def communicate(self):
        await asyncio.sleep(3600)

    def kill(self):
        self.killed = True

    async def wait(self):
        self.reaped = True


@pytest.mark.asyncio
async def test_cancel_kills_and_reaps_ffmpeg_and_reraises():
    process = _HangingProcess()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(_communicate_bounded(process), timeout=0.05)
    assert process.killed and process.reaped


@pytest.mark.asyncio
async def test_own_stall_limit_still_kills_and_reaps():
    process = _HangingProcess()
    with patch("media.audio.ffmpeg_service.FFMPEG_STALL_SECONDS", 0.05):
        with pytest.raises(RuntimeError, match="no progress"):
            await _communicate_bounded(process)
    assert process.killed and process.reaped


@pytest.fixture
def webm_file(tmp_path):
    src = tmp_path / "a.webm"
    src.write_bytes(b"x")
    return src


@pytest.mark.asyncio
async def test_max_duration_becomes_a_t_flag_and_is_absent_otherwise(webm_file, tmp_path):
    src = webm_file
    proc = MagicMock(returncode=0)
    proc.communicate = AsyncMock(return_value=(b"", b""))
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
        await FFmpegService().extract_audio(str(src), str(tmp_path / "o.wav"), max_duration=601.0)
        assert spawn.call_args.args[spawn.call_args.args.index("-t") + 1] == "601"
        await FFmpegService().extract_audio(str(src), str(tmp_path / "o.wav"))
        assert "-t" not in spawn.call_args.args
        assert {"-nostats", "-loglevel"} <= set(spawn.call_args.args)  # stderr is kept in memory (#23731)


class _Upload:
    # Every real caller hands over a FastAPI UploadFile, which always has .filename; the audio routes that
    # need one (clone/create/process-audio) send an audio-typed name, so the fake sends one too (#19088).
    filename = "clip.wav"

    def __init__(self, data: bytes, filename: str = "clip.wav"):
        self.filename = filename
        self._buf = io.BytesIO(data)

    async def read(self, size=-1):
        return self._buf.read(size)


@pytest.mark.asyncio
async def test_upload_over_the_byte_cap_is_413_and_under_it_is_read(monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_UPLOAD_MAX_BYTES", "10")
    with pytest.raises(HTTPException) as caught:
        await read_capped_audio(_Upload(b"x" * 11))  # over the cap is refused before the content is read
    assert caught.value.status_code == 413
    assert await read_capped_audio(_Upload(b"OggS" + b"x" * 6, "clip.ogg")) == b"OggS" + b"x" * 6
