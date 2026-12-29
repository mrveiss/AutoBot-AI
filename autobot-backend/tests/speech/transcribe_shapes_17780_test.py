# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The result shape of each Whisper-backed route is pinned, and they agree on confidence (#17780, #17778).

``POST /voice/transcribe`` is pinned (keys, 0.9 with text, 0.0 floor) in ``stt_transcribe_params_17778_test``.
This pins the multimodal side -- the ``result_data`` dict ``POST /api/multimodal/process/audio`` returns -- and
the one number the two promise together: 0.9 when there is text, 0.0 when there is none. (#17780 was filed when
one route used 0.5 for empty text; both are 0.0 on ``main``, so a regression to a different floor fails here.)
"""

from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import multimodal_processor.processors.voice as voice_module

#: The keys a successful transcription carries, before the optional embedding / GPU additions.
_RESULT_KEYS = {
    "type",
    "transcribed_text",
    "command_type",
    "confidence",
    "processing_device",
    "wav2vec_device",
    "audio_duration_seconds",
}


@pytest.fixture
def processor():
    with (
        patch.object(voice_module, "_get_torch", return_value=MagicMock(**{"cuda.is_available.return_value": False})),
        patch.object(voice_module.VoiceProcessor, "_load_models", lambda self: None),
        patch.object(voice_module, "whisper_device", return_value="cpu"),
    ):
        yield voice_module.VoiceProcessor()


def _build(processor, text: str) -> dict:
    return processor._build_voice_result(text, "unknown", np.zeros(16_000, dtype=np.float32), 16_000, None)


def test_the_multimodal_result_shape_is_pinned(processor) -> None:
    result = _build(processor, "hello")
    assert set(result) == _RESULT_KEYS | {"audio_embedding_missing"}  # built here with none (#24181)
    assert (result["type"], result["transcribed_text"], result["audio_duration_seconds"]) == (
        "voice_command",
        "hello",
        1.0,
    )


@pytest.mark.parametrize(("text", "confidence"), [("hello", 0.9), ("", 0.0)])
def test_multimodal_confidence_is_09_with_text_and_zero_without(processor, text, confidence) -> None:
    assert _build(processor, text)["confidence"] == confidence
    assert processor.calculate_confidence(_build(processor, text)) == confidence


def test_the_failure_result_shape_is_pinned(processor) -> None:
    result = processor._build_error_result(RuntimeError("boom"))
    assert set(result) == {"type", "error", "transcribed_text", "command_type", "confidence", "processing_device"}
    assert (result["command_type"], result["confidence"]) == ("error", 0.0)
