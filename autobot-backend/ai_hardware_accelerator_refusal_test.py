# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed embedding is an error, never a zero vector; image and audio skip the NPU worker (#24529)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

import ai_hardware_accelerator as module
from media.embedding_input import RefusedMediaError


@pytest.fixture
def accelerator(monkeypatch):
    built = module.AIHardwareAccelerator.__new__(module.AIHardwareAccelerator)
    built.device_status = {device: {"available": True} for device in module.HardwareDevice}
    built.device_metrics = {}
    built.clip_model = built.wav2vec_model = object()
    built._process_on_npu = AsyncMock()
    monkeypatch.setattr(module, "get_ai_accelerator", AsyncMock(return_value=built))
    return built


def _embed_on(content, modality: str, device: str | None = "GPU"):
    return module.accelerated_embedding_generation(content, modality, module.HardwareDevice[device] if device else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("modality", ["image", "audio", "video"])
async def test_content_that_cannot_be_embedded_is_raised_without_a_fallback(accelerator, modality) -> None:
    accelerator._process_on_cpu = AsyncMock()

    with pytest.raises(RefusedMediaError):
        await _embed_on(b"", modality)

    assert accelerator._process_on_cpu.await_count == 0


@pytest.mark.asyncio
async def test_an_internal_failure_is_an_error(accelerator, monkeypatch) -> None:
    monkeypatch.setattr(module, "embedding_image", AsyncMock(return_value=object()))
    accelerator._generate_image_embedding = MagicMock(side_effect=RuntimeError("device lost"))

    with pytest.raises(Exception, match="Embedding generation failed"):
        await _embed_on(b"png", "image")


@pytest.mark.asyncio
@pytest.mark.parametrize("device", ["NPU", None])
@pytest.mark.parametrize("modality", ["image", "audio"])
async def test_media_runs_on_the_gpu_whether_the_npu_is_asked_for_or_no_device(
    accelerator, monkeypatch, modality, device
) -> None:
    monkeypatch.setattr(module, "embedding_image", AsyncMock(return_value=object()))
    monkeypatch.setattr(module, "embedding_samples", AsyncMock(return_value=np.zeros(4)))
    accelerator._generate_image_embedding = MagicMock(return_value=np.array([1.0, 2.0]))
    accelerator._generate_audio_embedding = MagicMock(return_value=np.array([1.0, 2.0]))

    embedding = await _embed_on(b"file", modality, device)

    assert embedding.tolist() == [1.0, 2.0]
    assert accelerator._process_on_npu.await_count == 0
