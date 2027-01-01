# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The processors and the accelerator read text content as strict base64 (#24529)."""

import base64
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from PIL import Image

import ai_hardware_accelerator as accelerator_module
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


@pytest.mark.parametrize("method", ["_generate_image_embedding", "_generate_audio_embedding"])
def test_accelerator_refuses_text_that_is_not_base64(method, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(accelerator_module, "_get_torch", MagicMock())
    monkeypatch.setattr(accelerator_module, "_get_torch_F", MagicMock())
    path = tmp_path / "content.bin"
    path.write_bytes(_png())

    with pytest.raises(ValueError, match="base64"):
        getattr(accelerator_module.AIHardwareAccelerator, method)(SimpleNamespace(), str(path), "cpu")


def test_accelerator_decodes_an_uploaded_audio_file_as_audio(monkeypatch) -> None:
    monkeypatch.setattr(accelerator_module, "_get_torch", MagicMock())
    monkeypatch.setattr(accelerator_module, "_get_torch_F", MagicMock())
    decode = MagicMock(return_value=np.zeros(4, np.float32))
    monkeypatch.setattr(accelerator_module, "decode_audio_bytes", decode)
    stub = MagicMock()
    stub.wav2vec_processor.return_value = {}

    accelerator_module.AIHardwareAccelerator._generate_audio_embedding(stub, b"RIFF-file", "cpu")

    decode.assert_called_once_with(b"RIFF-file")
    assert stub.wav2vec_processor.call_args.args[0] is decode.return_value
