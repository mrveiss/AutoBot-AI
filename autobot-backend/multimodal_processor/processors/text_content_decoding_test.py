# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The processors and the accelerator read text content as strict base64 (#24529)."""

import base64
import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from media.embedding_input import RefusedMediaError, embedding_image, embedding_samples
from multimodal_processor.models import MultiModalInput
from multimodal_processor.processors.vision import VisionProcessor
from multimodal_processor.processors.voice import VoiceProcessor
from multimodal_processor.types import ModalityType, MultimodalProcessingIntent


def _png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (3, 2), "red").save(buffer, format="PNG")
    return buffer.getvalue()


def _audio(data) -> MultiModalInput:
    return MultiModalInput("a", ModalityType.AUDIO, MultimodalProcessingIntent.VOICE_COMMAND, data)


@pytest.mark.asyncio
async def test_vision_decodes_base64_text() -> None:
    image = await VisionProcessor._load_image(MagicMock(), base64.b64encode(_png()).decode())

    assert image.size == (3, 2)


@pytest.fixture
def png_path(tmp_path) -> Path:
    path = tmp_path / "pic.png"
    path.write_bytes(_png())
    return path


@pytest.mark.asyncio
async def test_vision_refuses_text_that_is_not_base64(png_path) -> None:
    with pytest.raises(ValueError, match="base64"):
        await VisionProcessor._load_image(MagicMock(), str(png_path))


@pytest.mark.asyncio
async def test_voice_refuses_text_that_is_not_base64(tmp_path) -> None:
    processor = VoiceProcessor.__new__(VoiceProcessor)
    processor._process_audio = AsyncMock()
    processor.processing_timeout = 5

    with pytest.raises(ValueError, match="base64"):
        await processor._process_input(_audio(str(Path(tmp_path) / "clip.wav")))

    assert processor._process_audio.called is False


@pytest.mark.asyncio
@pytest.mark.parametrize("prepare", [embedding_image, embedding_samples])
async def test_accelerator_input_refuses_text_that_is_not_base64(prepare, png_path) -> None:
    with pytest.raises(RefusedMediaError):
        await prepare(str(png_path))
