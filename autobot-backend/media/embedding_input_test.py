# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the embedding models are handed is decoded media, or a refusal (#24529)."""

from __future__ import annotations

import base64
import io
import wave
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from media.audio import long_upload
from media.embedding_input import RefusedMediaError, embedding_image, embedding_samples


def _mono_wav_bytes(rate: int, seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(bytes(2 * int(rate * seconds)))
    return buffer.getvalue()


def _grey_png() -> bytes:
    buffer = io.BytesIO()
    Image.new("L", (3, 2)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def limits(monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "2")
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    monkeypatch.setattr(long_upload, "_upload_seconds", AsyncMock(return_value=3.0))  # only asked of a long one


@pytest.mark.asyncio
@pytest.mark.parametrize("as_text", [False, True])
async def test_a_wav_becomes_samples_at_the_model_rate(as_text) -> None:
    data = _mono_wav_bytes(8000, 1.0)

    samples = await embedding_samples(base64.b64encode(data).decode() if as_text else data)

    assert len(samples) == 16000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"RIFF-corrupt",
        b"not audio at all",
        _mono_wav_bytes(16000, 0.0),
        _mono_wav_bytes(2000, 1.0),
        _mono_wav_bytes(16000, 3.0),
        None,
    ],
    ids=["empty", "corrupt", "not-audio", "no-samples", "rate-too-low", "too-long", "none"],
)
async def test_audio_that_cannot_be_embedded_is_refused(data) -> None:
    with pytest.raises(RefusedMediaError):
        await embedding_samples(data)


@pytest.mark.asyncio
async def test_an_image_file_becomes_an_rgb_image() -> None:
    image = await embedding_image(_grey_png())

    assert (image.mode, image.size) == ("RGB", (3, 2))


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [b"", b"not an image", _grey_png()[:20], None], ids=["empty", "other", "cut", "none"])
async def test_a_file_that_is_not_an_image_is_refused(data) -> None:
    with pytest.raises(RefusedMediaError):
        await embedding_image(data)
