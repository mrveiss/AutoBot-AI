# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failing graphics card costs one retry on the processor; an integrity failure costs none (#20095)."""

import contextlib
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from autobot_shared.pinned_model_registry import ModelIntegrityError
from media.audio import chunked_transcription, cpu_fallback, pipeline, recorded_model

_OOM = RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")


@pytest.fixture(autouse=True)
def _card(monkeypatch):
    monkeypatch.setattr(cpu_fallback, "_rest_until", 0.0)
    torch = SimpleNamespace(float32="float32", float16="float16", device=str, cuda=MagicMock())
    monkeypatch.setattr(cpu_fallback, "lazy_torch", lambda: torch)


def _pipe(*outcomes) -> MagicMock:
    pipe = MagicMock(device="cuda:0", side_effect=list(outcomes))
    pipe.model.dtype = "float16"
    return pipe


def _call(pipe, inputs="clip.webm"):
    return pipeline._call_pipe(pipe, inputs, timestamps=False, generate_kwargs=None)


def test_out_of_memory_is_retried_once_on_the_processor_with_the_same_pipeline():
    pipe = _pipe(_OOM, {"text": " hello "})
    assert _call(pipe).text == "hello"
    assert pipe.device == "cpu"
    pipe.model.to.assert_called_once_with(device="cpu", dtype="float32")
    assert not cpu_fallback.resting(), "out of memory is this call's problem: new loads may still use the card"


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
    assert pipe.call_count == 1 and not cpu_fallback.resting()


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
    assert pipeline._whisper_pipeline is None and cpu_fallback.resting()


def test_a_load_that_fails_on_the_card_is_built_once_more():
    built, loaded = [], MagicMock()

    def build(on_cpu):
        built.append(on_cpu)
        if len(built) == 1:
            raise RuntimeError("cuDNN error: CUDNN_STATUS_INTERNAL_ERROR")
        return loaded

    assert cpu_fallback.build_with_fallback(build) is loaded
    assert built == [False, True]


def test_a_load_is_retried_although_another_one_started_the_rest_meanwhile():
    built, loaded = [], MagicMock(device="cpu")

    def build(_on_cpu):
        built.append(1)
        if len(built) == 1:
            cpu_fallback._rest()  # another model failed on the card while this one was loading
            raise _OOM
        return loaded

    assert cpu_fallback.build_with_fallback(build) is loaded and len(built) == 2


@pytest.mark.parametrize("rests", [True, False])
def test_the_device_is_decided_once_however_the_rest_changes_during_the_load(monkeypatch, rests):
    """A rest that ends meanwhile leaves the pipeline marked to come back; one that starts marks nothing."""
    loaded, told = SimpleNamespace(device="cpu"), []
    if rests:
        cpu_fallback._rest()

    def build(on_cpu):
        told.append(on_cpu)
        monkeypatch.setattr(cpu_fallback, "_rest_until", 0.0 if rests else float("inf"))
        return loaded

    cpu_fallback.build_with_fallback(build)
    assert told == [rests] and hasattr(loaded, cpu_fallback._RETURN) is rests


def test_a_rest_that_ends_between_the_decision_and_the_load_does_not_change_the_device(monkeypatch):
    _a_card(monkeypatch)
    assert cpu_fallback.load_kwargs(pipeline.whisper_device_kwargs, True) == {"device": "cpu"}
    cpu_fallback._rest()
    assert cpu_fallback.load_kwargs(pipeline.whisper_device_kwargs, False)["device"] == "cuda"


def test_a_card_that_does_not_say_what_memory_is_free_leaves_the_load_to_the_processor(monkeypatch):
    torch = SimpleNamespace(cuda=MagicMock())
    torch.cuda.mem_get_info.side_effect = RuntimeError("CUDA driver error: unknown error")
    monkeypatch.setattr(recorded_model, "lazy_torch", lambda: torch)
    monkeypatch.setattr(recorded_model, "whisper_device_kwargs", lambda: {"device": "cuda"})
    assert recorded_model.free_memory_mb() > 0, "the host's own memory"
    assert cpu_fallback.load_kwargs(recorded_model.whisper_device_kwargs) == {"device": "cpu"}


def test_a_load_that_fails_its_integrity_check_is_not_built_again():
    build = MagicMock(side_effect=ModelIntegrityError("tampered"))
    with pytest.raises(ModelIntegrityError):
        cpu_fallback.build_with_fallback(build)
    assert build.call_count == 1 and not cpu_fallback.resting()


def _a_card(monkeypatch) -> None:
    torch = SimpleNamespace(float16="float16", cuda=MagicMock())
    torch.cuda.is_available.return_value = True
    monkeypatch.setattr(pipeline, "lazy_torch", lambda: torch)
    monkeypatch.setenv("AUTOBOT_WHISPER_DEVICE", "auto")


def test_a_resting_card_takes_no_new_load_and_the_host_still_has_it(monkeypatch):
    _a_card(monkeypatch)
    cpu_fallback._rest()
    assert cpu_fallback.load_kwargs(pipeline.whisper_device_kwargs) == {"device": "cpu"}, "named, never left to choose"
    assert pipeline.whisper_device_kwargs()["device"] == "cuda", "a rest must not look like a host without a card"


def test_the_card_is_tried_again_after_the_cool_down(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cpu_fallback, "time", SimpleNamespace(monotonic=lambda: now[0]))
    pipe = _pipe(_OOM, {"text": "one"}, {"text": "two"}, {"text": "three"})
    _call(pipe)
    _call(pipe)
    assert pipe.device == "cpu", "still cooling down"
    now[0] += cpu_fallback.COOL_DOWN_SECONDS + 1
    assert _call(pipe).text == "three" and pipe.device == "cuda:0"
    assert pipe.model.to.call_args.kwargs == {"device": "cuda:0", "dtype": "float16"}


@pytest.mark.parametrize("cool_down", [300, 0])
def test_the_speech_pipeline_is_built_through_the_fallback(monkeypatch, cool_down):
    """The retry is on the processor also when the rest is over before it starts."""
    _a_card(monkeypatch)
    monkeypatch.setattr(cpu_fallback, "COOL_DOWN_SECONDS", cool_down)
    asked = []

    def build(*_args, **kwargs):
        asked.append(kwargs.get("device"))
        if len(asked) == 1:
            raise _OOM
        return MagicMock()

    monkeypatch.setattr(pipeline, "hf_pipeline", build)
    pipeline.build_speech_pipeline("some/model", "a" * 40)
    assert asked == ["cuda", "cpu"]


def test_a_pipeline_built_again_stays_off_the_card_although_the_rest_is_over(monkeypatch):
    _a_card(monkeypatch)
    asked = []
    monkeypatch.setattr(pipeline, "hf_pipeline", lambda *_a, **kw: asked.append(kw["device"]) or MagicMock())
    monkeypatch.setattr(cpu_fallback, "load_again", lambda model_id, build: build(model_id, "a" * 40))
    first = pipeline.build_speech_pipeline("some/model", "a" * 40)
    again = getattr(first, cpu_fallback._REBUILD)()
    assert asked == ["cuda", "cpu"] and not cpu_fallback.resting()
    assert cpu_fallback._RETURN in vars(again), "and it is tried on the card again later"


def test_moving_the_model_has_a_time_budget_of_its_own(monkeypatch):
    now, left = [1000.0], []
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(cpu_fallback, "time", clock)
    monkeypatch.setattr(pipeline, "time", clock)
    monkeypatch.setattr(pipeline, "inference_budget_seconds", lambda seconds: 900.0 if seconds is None else 10.0)
    pipe = _pipe()

    def run(*_args, **_kwargs):
        left.append(pipeline._holder_deadline - now[0])
        if len(left) == 1:
            now[0] += 9.0
            raise _OOM
        return {"text": "heard"}

    def move(**_kwargs):
        now[0] += 60.0  # longer than the inference itself may take
        assert not pipeline._inference_overdue()

    pipe.side_effect, pipe.model.to.side_effect = run, move
    assert _call(pipe, {"raw": [0.0] * 16000, "sampling_rate": 16000}).text == "heard"
    assert left == [10.0, 10.0]


def test_a_language_pipeline_that_cannot_be_moved_is_dropped_from_its_cache(monkeypatch):
    pipe = _pipe(_OOM)
    pipe.model.to.side_effect = RuntimeError("CUDA error: unspecified launch failure")
    monkeypatch.setattr(recorded_model, "_loaded", {"lv/model": pipe})
    with pytest.raises(RuntimeError):
        _call(pipe)
    assert recorded_model._loaded == {}


def test_a_score_is_taken_again_on_the_processor(monkeypatch):
    monkeypatch.setattr(pipeline, "lazy_torch", MagicMock)
    monkeypatch.setattr(pipeline, "_leading_clip", lambda _path, _seconds: [0.0] * 16000)
    pipe = MagicMock(device="cuda:0")
    pipe.model.generate.side_effect = [_OOM, MagicMock()]
    scores = MagicMock()
    scores.__getitem__.return_value.numel.return_value = 1
    scores.__getitem__.return_value.mean.return_value = -0.5
    pipe.model.compute_transition_scores.return_value = scores
    assert pipeline.transcription_score(pipe, "clip.wav", "lv") == -0.5
    assert pipe.device != "cuda:0"


def test_the_first_step_logits_are_taken_again_on_the_processor(monkeypatch):
    monkeypatch.setattr(pipeline, "lazy_torch", MagicMock)
    pipe = MagicMock(device="cuda:0")
    pipe.model.side_effect = [_OOM, MagicMock()]
    pipeline._first_step_logits(pipe, [0.0] * 16000)
    assert pipe.model.call_count == 2


def test_a_piece_of_a_long_recording_gets_the_retry(tmp_path, monkeypatch):
    """The model itself must reach the retry: the start and stop hook runs beside it, not instead of it."""

    @contextlib.contextmanager
    def turn_slice(*_span):
        yield str(tmp_path / "piece.wav"), 0.1

    monkeypatch.setattr(chunked_transcription, "turn_slice", turn_slice)
    monkeypatch.setattr(pipeline, "pcm_for_model", lambda _path, **_kw: [0.0] * 16000)
    pipe, started = _pipe(_OOM, {"text": "heard"}), MagicMock()
    text, _rms = chunked_transcription._run_piece(pipe, "a.wav", (0.0, 1.0), "lv", threading.Event(), started)
    assert text == "heard" and pipe.call_count == 2 and started.called


@pytest.mark.parametrize("configured", [{}, {"device": "cuda", "torch_dtype": "float16"}])
def test_every_load_names_its_device(configured):
    assert cpu_fallback.load_kwargs(lambda: configured)["device"] in ("cpu", "cuda")


def test_a_pipeline_that_cannot_be_moved_is_built_afresh_and_the_call_still_runs(monkeypatch):
    stuck, fresh = _pipe(_OOM), MagicMock(device="cpu", return_value={"text": "heard"})
    stuck.model.to.side_effect = RuntimeError("CUDA error: unspecified launch failure")
    rebuild = MagicMock(return_value=fresh)
    stuck.autobot_rebuild = rebuild
    monkeypatch.setattr(pipeline, "_whisper_pipeline", stuck)
    assert _call(stuck).text == "heard"
    assert pipeline._whisper_pipeline is fresh
    assert _call(stuck).text == "heard", "a caller still holding the old one is sent to the new one"
    assert rebuild.call_count == 1 and stuck.call_count == 1
