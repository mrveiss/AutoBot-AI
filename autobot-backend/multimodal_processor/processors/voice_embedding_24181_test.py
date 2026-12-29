# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice embedding runs off the event loop, survives a failing card, and never costs the text (#24181)."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from media.audio import cpu_fallback
from multimodal_processor.processors import voice as voice_module
from multimodal_processor.processors import voice_embedding

_OOM = RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
_CLIP = np.zeros(1600, dtype=np.float32)


@pytest.fixture(autouse=True)
def _torch(monkeypatch):
    torch = MagicMock(float32="float32", float16="float16", device=str)
    torch.mean.return_value.cpu.return_value.numpy.return_value = np.ones((1, 4))
    monkeypatch.setattr(voice_embedding, "lazy_torch", lambda: torch)
    monkeypatch.setattr(cpu_fallback, "lazy_torch", lambda: torch)
    monkeypatch.setattr(cpu_fallback, "_rest_until", 0.0)


@pytest.fixture
def processor():
    with (
        patch.object(voice_module, "_get_torch", return_value=MagicMock(**{"cuda.is_available.return_value": False})),
        patch.object(voice_module.VoiceProcessor, "_load_models", lambda self: None),
        patch.object(voice_module, "whisper_device", return_value="cpu"),
    ):
        built = voice_module.VoiceProcessor()
        with (
            patch.object(built, "_validate_audio_models_available"),
            patch.object(built, "_transcribe_with_whisper", return_value="open the door"),
            patch.object(built, "_reject_silence_hallucination", lambda text, *_: text),
        ):
            yield built


async def _heard(processor) -> dict:
    return await processor._process_audio(SimpleNamespace(data=_CLIP))


def _embedder(*model_loads) -> voice_embedding.VoiceEmbedder:
    """A real embedder over fake model classes, told to use the card."""
    model_class = MagicMock()
    model_class.from_pretrained.side_effect = list(model_loads)
    processor_class = MagicMock()
    processor_class.from_pretrained.return_value.return_value = {"input_values": MagicMock()}
    with (
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="4" * 40),
        patch("autobot_shared.pinned_model_registry.verify_cached_model"),
    ):
        return voice_embedding.VoiceEmbedder(processor_class, model_class, card=True)


def _loaded(*, fails: BaseException | None = None) -> MagicMock:
    model = MagicMock(dtype="float16")
    model.to.return_value = model
    if fails:
        model.wav2vec2.side_effect = [fails, MagicMock()]
    return model


@pytest.mark.asyncio
async def test_the_embedding_runs_off_the_event_loop(processor) -> None:
    ran_on = []
    model = SimpleNamespace(device="cpu")

    def embed(*_args):
        ran_on.append(threading.get_ident())
        return np.ones((1, 4))

    processor._embedder = SimpleNamespace(embed=embed, model=model)
    result = await _heard(processor)
    assert ran_on and ran_on[0] != threading.get_ident()
    assert result["audio_embedding_shape"] == [1, 4] and "audio_embedding_missing" not in result


def test_a_card_failure_while_loading_is_built_once_more_on_the_processor() -> None:
    model = _loaded()
    embedder = _embedder(_OOM, model)
    assert embedder.model is model
    model.to.assert_called_once_with("cpu")


def test_a_card_failure_while_embedding_is_retried_once_on_the_processor() -> None:
    model = _loaded(fails=_OOM)
    embedder = _embedder(model)
    assert embedder.embed(_CLIP, 16_000, 1.0).shape == (1, 4)
    assert model.wav2vec2.call_count == 2
    model.to.assert_called_with(device="cpu", dtype="float32")


def test_a_model_that_cannot_leave_the_card_is_built_afresh_off_it() -> None:
    stuck, fresh = _loaded(fails=_OOM), _loaded()
    stuck.to.side_effect = [stuck, RuntimeError("CUDA error: driver")]  # onto the card, and not off it again
    embedder = _embedder(stuck)
    embedder._model_class.from_pretrained.side_effect = [fresh]
    with (
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="4" * 40),
        patch("autobot_shared.pinned_model_registry.verify_cached_model"),
    ):
        assert embedder.embed(_CLIP, 16_000, 1.0).shape == (1, 4)
    fresh.to.assert_called_once_with("cpu")
    assert embedder.model is fresh


def test_a_stuck_release_holds_up_one_thread_and_not_one_per_clip(monkeypatch) -> None:
    entered, go, calls = threading.Event(), threading.Event(), []

    def stuck() -> None:
        calls.append(1)
        entered.set()
        go.wait(5)

    monkeypatch.setattr(cpu_fallback, "lazy_torch", lambda: SimpleNamespace(cuda=SimpleNamespace(empty_cache=stuck)))
    first = threading.Thread(target=cpu_fallback.release_cached_memory)
    first.start()
    try:
        assert entered.wait(5)
        cpu_fallback.release_cached_memory()  # returns at once
        assert calls == [1]
    finally:
        go.set()
        first.join(5)
    cpu_fallback.release_cached_memory()  # and the next one is made again
    assert calls == [1, 1]


@pytest.mark.asyncio
async def test_the_text_is_returned_when_the_embedding_fails(processor) -> None:
    processor._embedder = SimpleNamespace(embed=MagicMock(side_effect=RuntimeError("broken")), model=None)
    result = await _heard(processor)
    assert (result["transcribed_text"], result["audio_embedding_missing"]) == ("open the door", True)
    assert "audio_embedding" not in result and "error" not in result


@pytest.mark.asyncio
async def test_no_embedding_is_started_when_no_time_is_left(processor) -> None:
    embed = MagicMock(return_value=np.ones((1, 4)))
    processor._embedder = SimpleNamespace(embed=embed, model=None)
    passed = asyncio.get_running_loop().time() - 1
    assert await processor._embedding_or_none(_CLIP, 16_000, passed) is None
    embed.assert_not_called()


def test_input_that_took_all_the_time_never_reaches_the_model(monkeypatch) -> None:
    model = _loaded()
    embedder = _embedder(model)
    before_and_after_preparing = iter([0.0, 5.0])
    monkeypatch.setattr(voice_embedding, "time", SimpleNamespace(monotonic=lambda: next(before_and_after_preparing)))
    with pytest.raises(TimeoutError):
        embedder.embed(_CLIP, 16_000, 4.0)
    model.wav2vec2.assert_not_called()


@pytest.mark.asyncio
async def test_the_text_is_returned_when_the_card_cannot_release_its_memory(processor, monkeypatch) -> None:
    broken = MagicMock(**{"cuda.empty_cache.side_effect": RuntimeError("CUDA error: driver")})
    monkeypatch.setattr(cpu_fallback, "lazy_torch", lambda: broken)
    processor._embedder = SimpleNamespace(embed=MagicMock(return_value=np.ones((1, 4))), model=None)
    result = await _heard(processor)
    await asyncio.get_running_loop().shutdown_default_executor()  # nobody waits for the release but this test
    broken.cuda.empty_cache.assert_called_once_with()
    assert result["transcribed_text"] == "open the door" and "error" not in result


@pytest.mark.asyncio
async def test_the_text_is_returned_when_the_card_cannot_be_asked_for_its_memory(processor) -> None:
    broken = MagicMock(**{"cuda.memory_allocated.side_effect": RuntimeError("CUDA error: driver")})
    processor._embedder = SimpleNamespace(embed=MagicMock(return_value=np.ones((1, 4))), model=None)
    with patch.object(voice_module, "_get_torch", return_value=broken):
        result = await _heard(processor)
    assert result["transcribed_text"] == "open the door" and "error" not in result


def test_a_model_that_did_not_load_does_not_stop_transcription(processor) -> None:
    assert processor.wav2vec_model is None
    with (
        patch.object(voice_module, "AUDIO_MODELS_AVAILABLE", True),
        patch.object(processor, "whisper_available", return_value=True),
    ):
        voice_module.VoiceProcessor._validate_audio_models_available(processor)
