# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failing graphics card costs one retry on the processor; an integrity failure costs none (#20095)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.pinned_model_registry import ModelIntegrityError
from media.audio import cpu_fallback, pipeline

_OOM = RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")


@pytest.fixture(autouse=True)
def _card(monkeypatch):
    monkeypatch.setattr(cpu_fallback, "_forced", False)
    torch = SimpleNamespace(float32="float32", device=str, cuda=MagicMock())
    monkeypatch.setattr(cpu_fallback, "lazy_torch", lambda: torch)


def _pipe(*outcomes) -> MagicMock:
    pipe = MagicMock(device="cuda:0", side_effect=list(outcomes))
    return pipe


def _call(pipe, inputs="clip.webm"):
    return pipeline._call_pipe(pipe, inputs, timestamps=False, generate_kwargs=None)


def test_out_of_memory_is_retried_once_on_the_processor_with_the_same_pipeline():
    pipe = _pipe(_OOM, {"text": " hello "})
    assert _call(pipe).text == "hello"
    assert pipe.device == "cpu" and cpu_fallback.forced()
    pipe.model.to.assert_called_once_with(device="cpu", dtype="float32")
    assert pipeline.whisper_device_kwargs() == {}


def test_the_retry_is_handed_the_samples_again():
    seen = []

    def run(inputs, **_kwargs):
        seen.append(sorted(inputs))
        inputs.clear()  # what the real pipeline does to the dict
        if len(seen) == 1:
            raise _OOM
        return {"text": "ok"}

    pipe = MagicMock(device="cuda:0", side_effect=run)
    _call(pipe, {"raw": [0.0] * 16000, "sampling_rate": 16000})
    assert seen == [["raw", "sampling_rate"]] * 2


@pytest.mark.parametrize(
    "error", [ModelIntegrityError("CUDA out of memory"), ValueError("bad argument"), KeyError("x")]
)
def test_an_integrity_failure_or_a_programming_error_is_not_retried(error):
    pipe = _pipe(error)
    with pytest.raises(type(error)):
        _call(pipe)
    assert pipe.call_count == 1 and not cpu_fallback.forced()


def test_a_second_failure_is_raised_not_retried_again():
    pipe = _pipe(_OOM, _OOM, {"text": "never"})
    with pytest.raises(RuntimeError):
        _call(pipe)
    assert pipe.call_count == 2


def test_a_pipeline_that_cannot_be_moved_is_forgotten(monkeypatch):
    pipe = _pipe(_OOM)
    pipe.model.to.side_effect = RuntimeError("CUDA error: unspecified launch failure")
    monkeypatch.setattr(pipeline, "_whisper_pipeline", pipe)
    with pytest.raises(RuntimeError):
        _call(pipe)
    assert pipeline._whisper_pipeline is None and cpu_fallback.forced()


def test_a_load_that_fails_on_the_card_is_built_once_more():
    built = []

    def build():
        built.append(cpu_fallback.forced())
        if len(built) == 1:
            raise RuntimeError("cuDNN error: CUDNN_STATUS_INTERNAL_ERROR")
        return "pipe"

    assert cpu_fallback.build_with_fallback(build) == "pipe"
    assert built == [False, True]


def test_a_load_that_fails_its_integrity_check_is_not_built_again():
    build = MagicMock(side_effect=ModelIntegrityError("tampered"))
    with pytest.raises(ModelIntegrityError):
        cpu_fallback.build_with_fallback(build)
    assert build.call_count == 1 and not cpu_fallback.forced()
