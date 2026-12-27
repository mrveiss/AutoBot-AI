# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CLIP/Wav2Vec2 model loading resolves and verifies a pinned revision (#13034).

``transformers``/``librosa`` aren't installed in this dev environment (heavy
ML deps this test doesn't otherwise need), and ``ai_hardware_accelerator.py``
gates its ``CLIPModel``/``CLIPProcessor``/``Wav2Vec2*`` names behind a
module-level ``try/except ImportError`` evaluated once at import time --
injecting fakes into ``sys.modules`` and reloading the module is what makes
that guard resolve ``True`` here, not a patch on an already-failed import.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def aha_module():
    """ai_hardware_accelerator, reloaded with transformers/librosa faked in."""
    fake_transformers = types.ModuleType("transformers")
    fake_transformers.CLIPModel = MagicMock(name="CLIPModel")  # type: ignore[attr-defined]
    fake_transformers.CLIPProcessor = MagicMock(name="CLIPProcessor")  # type: ignore[attr-defined]
    fake_transformers.Wav2Vec2Model = MagicMock(name="Wav2Vec2Model")  # type: ignore[attr-defined]
    fake_transformers.Wav2Vec2Processor = MagicMock(name="Wav2Vec2Processor")  # type: ignore[attr-defined]
    fake_librosa = types.ModuleType("librosa")

    saved_transformers = sys.modules.get("transformers")
    saved_librosa = sys.modules.get("librosa")
    sys.modules["transformers"] = fake_transformers
    sys.modules["librosa"] = fake_librosa
    try:
        import ai_hardware_accelerator as aha

        importlib.reload(aha)
        assert aha.MULTIMODAL_MODELS_AVAILABLE is True, "fakes did not satisfy the module's import guard"
        yield aha
    finally:
        if saved_transformers is None:
            sys.modules.pop("transformers", None)
        else:
            sys.modules["transformers"] = saved_transformers
        if saved_librosa is None:
            sys.modules.pop("librosa", None)
        else:
            sys.modules["librosa"] = saved_librosa
        importlib.reload(aha)  # restore the module to its real (deps-missing) state for other tests


def test_initialize_clip_model_passes_the_pinned_revision(aha_module):
    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)

    with (
        patch.object(aha_module, "_get_torch", return_value=MagicMock(cuda=MagicMock(is_available=lambda: False))),
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="deadbeef" * 5) as mock_get,
        patch("autobot_shared.pinned_model_registry.verify_cached_model") as mock_verify,
    ):
        accel._initialize_clip_model(device="cpu")

    mock_get.assert_called_once_with("openai/clip-vit-base-patch32")
    aha_module.CLIPProcessor.from_pretrained.assert_called_once_with(
        "openai/clip-vit-base-patch32", revision="deadbeef" * 5
    )
    assert aha_module.CLIPModel.from_pretrained.call_args.args == ("openai/clip-vit-base-patch32",)
    assert aha_module.CLIPModel.from_pretrained.call_args.kwargs["revision"] == "deadbeef" * 5
    mock_verify.assert_called_once_with("openai/clip-vit-base-patch32")


def test_initialize_wav2vec_model_passes_the_pinned_revision(aha_module):
    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)

    with (
        patch.object(aha_module, "_get_torch", return_value=MagicMock(cuda=MagicMock(is_available=lambda: False))),
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="cafebabe" * 5) as mock_get,
        patch("autobot_shared.pinned_model_registry.verify_cached_model") as mock_verify,
    ):
        accel._initialize_wav2vec_model(device="cpu")

    mock_get.assert_called_once_with("facebook/wav2vec2-base-960h")
    aha_module.Wav2Vec2Processor.from_pretrained.assert_called_once_with(
        "facebook/wav2vec2-base-960h", revision="cafebabe" * 5
    )
    assert aha_module.Wav2Vec2Model.from_pretrained.call_args.args == ("facebook/wav2vec2-base-960h",)
    assert aha_module.Wav2Vec2Model.from_pretrained.call_args.kwargs["revision"] == "cafebabe" * 5
    mock_verify.assert_called_once_with("facebook/wav2vec2-base-960h")


# ---------------------------------------------------------------------------
# #17124 -- fail-open regression: a failed integrity check must never leave
# a tampered model assigned and reachable.
# ---------------------------------------------------------------------------


def test_initialize_clip_model_never_assigns_when_integrity_check_fails(aha_module):
    from autobot_shared.pinned_model_registry import ModelIntegrityError

    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    accel.clip_model = None
    accel.clip_processor = None

    with (
        patch.object(aha_module, "_get_torch", return_value=MagicMock(cuda=MagicMock(is_available=lambda: False))),
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="deadbeef" * 5),
        patch("autobot_shared.pinned_model_registry.verify_cached_model", side_effect=ModelIntegrityError("tampered")),
        pytest.raises(ModelIntegrityError),
    ):
        accel._initialize_clip_model(device="cpu")

    assert accel.clip_model is None, "a tampered model must never be assigned to self.clip_model"
    assert accel.clip_processor is None, "a tampered processor must never be assigned to self.clip_processor"


def test_initialize_wav2vec_model_never_assigns_when_integrity_check_fails(aha_module):
    from autobot_shared.pinned_model_registry import ModelIntegrityError

    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    accel.wav2vec_model = None
    accel.wav2vec_processor = None

    with (
        patch.object(aha_module, "_get_torch", return_value=MagicMock(cuda=MagicMock(is_available=lambda: False))),
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="cafebabe" * 5),
        patch("autobot_shared.pinned_model_registry.verify_cached_model", side_effect=ModelIntegrityError("tampered")),
        pytest.raises(ModelIntegrityError),
    ):
        accel._initialize_wav2vec_model(device="cpu")

    assert accel.wav2vec_model is None, "a tampered model must never be assigned to self.wav2vec_model"
    assert accel.wav2vec_processor is None, "a tampered processor must never be assigned to self.wav2vec_processor"


async def test_initialize_multimodal_models_swallows_integrity_error_but_leaves_attributes_none(aha_module):
    """The caller logs and continues (so one bad model doesn't crash the whole
    accelerator), but it must never end up with a tampered model reachable."""
    from autobot_shared.pinned_model_registry import ModelIntegrityError

    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    accel.clip_model = None
    accel.clip_processor = None
    accel.wav2vec_model = None
    accel.wav2vec_processor = None

    with (
        patch.object(aha_module, "_get_torch", return_value=MagicMock(cuda=MagicMock(is_available=lambda: False))),
        patch.object(accel, "_initialize_clip_model", side_effect=ModelIntegrityError("tampered clip")),
        patch.object(accel, "_initialize_wav2vec_model"),
        patch.object(accel, "_initialize_projection_matrices"),
    ):
        await accel._initialize_multimodal_models()  # must not raise -- logged and swallowed

    assert accel.clip_model is None
    assert accel.clip_processor is None


async def test_the_models_load_off_the_event_loop(aha_module):
    """#15742: loading them on the loop held it for half a minute, and database queries waiting on it timed out."""
    import threading

    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    threads = []
    names = ("_initialize_clip_model", "_initialize_wav2vec_model", "_initialize_projection_matrices")
    for name in names:
        setattr(accel, name, lambda _device: threads.append(threading.current_thread()))

    with patch.object(aha_module, "_get_torch", return_value=MagicMock()):
        await accel._initialize_multimodal_models()

    assert len(threads) == len(names)
    assert threading.current_thread() not in threads


async def test_nobody_is_handed_the_accelerator_before_it_is_ready(aha_module, monkeypatch):
    """The loop runs other callers while the models load, so the instance may be published only afterwards."""
    published = []

    class _Loading:
        async def initialize(self):
            published.append(aha_module._ai_accelerator)

    monkeypatch.setattr(aha_module, "_ai_accelerator", None)
    monkeypatch.setattr(aha_module, "AIHardwareAccelerator", _Loading)

    accelerator = await aha_module.get_ai_accelerator()

    assert published == [None]
    assert aha_module._ai_accelerator is accelerator


async def test_a_cancelled_caller_does_not_start_a_second_load(aha_module, monkeypatch):
    """The models load in a thread that a cancel cannot stop: the next caller must join that build, not add one."""
    builds, loading, loaded = [], asyncio.Event(), asyncio.Event()

    class _Loading:
        async def initialize(self):
            builds.append(self)
            loading.set()
            await loaded.wait()

    monkeypatch.setattr(aha_module, "_ai_accelerator", None)
    monkeypatch.setattr(aha_module, "AIHardwareAccelerator", _Loading)

    first = asyncio.create_task(aha_module.get_ai_accelerator())
    await loading.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(aha_module.get_ai_accelerator())
    await asyncio.sleep(0)
    loaded.set()

    accelerator = await second
    assert builds == [accelerator] and aha_module._ai_accelerator is accelerator


async def test_a_failed_build_is_tried_again_by_the_next_caller(aha_module, monkeypatch):
    built = MagicMock(initialize=AsyncMock(side_effect=[RuntimeError("no memory"), None]))
    monkeypatch.setattr(aha_module, "_ai_accelerator", None)
    monkeypatch.setattr(aha_module, "AIHardwareAccelerator", lambda: built)

    with pytest.raises(RuntimeError):
        await aha_module.get_ai_accelerator()
    assert aha_module._ai_accelerator is None
    assert await aha_module.get_ai_accelerator() is built


async def test_a_torch_that_does_not_import_leaves_the_gpu_unavailable_and_raises_nothing(aha_module):
    """The accelerator still serves through the NPU and the CPU; raising here would leave no accelerator at all."""
    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    gpu = aha_module.HardwareDevice.GPU
    accel.device_status = {gpu: {"available": True, "last_check": None}}

    with patch.object(aha_module, "_get_torch", side_effect=ImportError("no torch")):
        await accel._check_gpu_availability()

    assert accel.device_status[gpu]["available"] is False


@pytest.mark.parametrize("gpu", [True, False])
@pytest.mark.parametrize("load, model", [("clip", "CLIPModel"), ("wav2vec", "Wav2Vec2Model")])
def test_a_model_is_halved_after_loading_never_while_loading(aha_module, load, model, gpu):
    """from_pretrained(dtype) sets torch's default for the whole process until it returns, other threads too."""
    accel = aha_module.AIHardwareAccelerator.__new__(aha_module.AIHardwareAccelerator)
    torch = MagicMock(cuda=MagicMock(is_available=lambda: gpu))

    with (
        patch.object(aha_module, "_get_torch", return_value=torch),
        patch("autobot_shared.pinned_model_registry.get_pinned_revision", return_value="deadbeef" * 5),
        patch("autobot_shared.pinned_model_registry.verify_cached_model"),
    ):
        getattr(accel, f"_initialize_{load}_model")(device="its-device")

    from_pretrained = getattr(aha_module, model).from_pretrained
    assert from_pretrained.call_args.kwargs["torch_dtype"] is torch.float32
    from_pretrained.return_value.to.assert_called_once_with("its-device", torch.float16 if gpu else torch.float32)
