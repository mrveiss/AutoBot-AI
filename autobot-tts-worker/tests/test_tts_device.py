# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#13766: the speech model runs on the card when it can, and moves to the processor when the card fails.

Runs the deployed ``tts_device.py`` and the worker's OWN fallback, with torch and pocket_tts faked.
"""

import asyncio
import contextlib
import logging
import sys
import tempfile
import threading
import types
import weakref
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from testkit.tts_worker_template import load_tts_device, load_tts_worker_template, render_template

_OUT_OF_MEMORY = RuntimeError("CUDA out of memory. Tried to allocate 20.00 MiB")


def _device(available: bool = True, free_mb: int = 8000):
    device = load_tts_device()
    torch = MagicMock()
    torch.cuda.is_available.return_value = available
    torch.cuda.mem_get_info.return_value = (free_mb * 2**20, 0)
    device._torch = lambda: torch
    return device


def test_a_card_with_room_takes_the_model():
    model = MagicMock()

    assert _device().load_on_best_device(lambda: model, 2048) == (model, "cuda", None)
    model.to.assert_called_once_with("cuda")


@pytest.mark.parametrize(
    ("available", "free_mb", "why"),
    [(False, 8000, "no NVIDIA card"), (True, 100, "100 MiB free")],
    ids=["no-card", "card-full"],
)
def test_without_a_usable_card_the_model_stays_on_the_processor(available, free_mb, why):
    model = MagicMock()

    loaded, device, note = _device(available, free_mb).load_on_best_device(lambda: model, 2048)

    assert (loaded, device) == (model, "cpu") and why in note
    model.to.assert_not_called()


def test_a_move_that_fails_loads_a_fresh_model_on_the_processor():
    first, second = MagicMock(), MagicMock()
    first.to.side_effect = _OUT_OF_MEMORY
    load = MagicMock(side_effect=[first, second])

    assert _device().load_on_best_device(load, 2048)[:2] == (second, "cpu")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_OUT_OF_MEMORY, True),
        (RuntimeError("cuDNN error"), True),
        (RuntimeError("bad text"), False),
        (ValueError("cuda"), False),
    ],
)
def test_only_a_failure_of_the_card_moves_the_model(error, expected):
    assert load_tts_device().is_card_failure(error) is expected


def _worker(card_model, cpu_model):
    """The worker's own fallback and synthesis, with the model on the card."""
    worker = load_tts_worker_template(
        {"_run_synthesis"},
        provide={"_to_wav_bytes": lambda audio, rate: audio, "_get_voice_state": lambda voice_id, model: "state"},
    )
    worker.update(_model=card_model, logger=logging.getLogger("tts-worker-test"))
    worker["_card"].device = "cuda"
    pocket = types.SimpleNamespace(TTSModel=types.SimpleNamespace(load_model=lambda: cpu_model))
    return worker, patch.dict(sys.modules, {"pocket_tts": pocket})


def test_a_render_that_runs_out_of_card_memory_is_done_on_the_processor():
    card, cpu = MagicMock(), MagicMock()
    card.generate_audio.side_effect = _OUT_OF_MEMORY
    cpu.generate_audio.return_value = b"audio"
    worker, pocket = _worker(card, cpu)

    with pocket:
        assert worker["_run_synthesis"]("hi", "alba") == b"audio"

    assert worker["_card"].device == "cpu" and "the card failed" in worker["_card"].note


def test_any_other_failure_is_not_retried():
    card = MagicMock()
    card.generate_audio.side_effect = RuntimeError("bad text")
    worker, pocket = _worker(card, MagicMock())

    with pocket, pytest.raises(RuntimeError, match="bad text"):
        worker["_run_synthesis"]("hi", "alba")

    assert card.generate_audio.call_count == 1


@pytest.mark.parametrize(("sent_first", "expected"), [(False, ["a", "b"]), (True, None)])
def test_a_stream_starts_again_only_when_nothing_was_sent(sent_first, expected):
    attempts = []

    def render():
        attempts.append(1)
        if len(attempts) == 1:
            if sent_first:
                yield "a"
            raise _OUT_OF_MEMORY
        yield from ["a", "b"]

    fall_back = MagicMock(return_value=True)
    chunks = load_tts_device().streamed(render, fall_back)

    if expected is None:
        with pytest.raises(RuntimeError):
            list(chunks)
    else:
        assert list(chunks) == expected
    fall_back.assert_called_once()


def test_the_startup_log_and_health_say_which_device_is_used() -> None:
    source = render_template()

    assert '"device": _card.device,' in source
    assert '"device_note": _card.note,' in source
    assert "loaded on %s" in source


_MISMATCH = "Expected all tensors to be on the same device, but found at least two devices, cuda:0 and cpu!"


def test_a_device_mismatch_is_not_a_failure_of_the_card_and_health_says_it():
    card = MagicMock()
    card.generate_audio.side_effect = RuntimeError(_MISMATCH)
    worker = load_tts_worker_template(
        {"_run_synthesis", "_compute_degraded_state"},
        provide={"_to_wav_bytes": lambda audio, rate: audio, "_get_voice_state": lambda voice_id, model: "state"},
    )
    worker.update(_model=card)
    worker["_card"].device = "cuda"

    with pytest.raises(RuntimeError, match="same device"):
        worker["_run_synthesis"]("hi", "alba")

    assert card.generate_audio.call_count == 1 and worker["_card"].device == "cuda"
    degraded, reason = worker["_compute_degraded_state"]()
    assert degraded and "different devices" in reason and "cuda:0" not in reason


def test_the_processor_s_model_is_read_again_and_nothing_of_the_card_s_is_left_when_memory_is_given_back():
    card, cpu = MagicMock(), MagicMock(has_voice_cloning=False)
    card.generate_audio.side_effect = RuntimeError("CUDA out of memory")
    worker, pocket = _worker(card, cpu)
    worker["_voice_cache"]["alba"] = "state on the card"
    seen = []
    worker["tts_device"].release_card = lambda: seen.append((worker["_model"] is cpu, dict(worker["_voice_cache"])))

    with pocket:
        worker["_run_synthesis"]("hi", "alba")

    assert seen == [(True, {})]
    assert worker["_voice_cloning_loaded"] is False


def test_nothing_computed_on_the_processor_is_left_when_the_model_goes_back_to_the_card():
    """A voice state made on one device fails on the other, so a move in either direction empties the cache."""
    card, cpu = MagicMock(), MagicMock()
    card.generate_audio.side_effect = _OUT_OF_MEMORY
    worker, pocket = _worker(card, cpu)
    torch = MagicMock()
    torch.cuda.is_available.return_value = True
    torch.cuda.mem_get_info.return_value = (8000 * 2**20, 0)
    worker["tts_device"]._torch = lambda: torch

    with pocket:
        worker["_run_synthesis"]("hi", "alba")
        worker["_voice_cache"]["alba"] = "state on the processor"
        worker["_card"]._clock = lambda: float("inf")
        worker["_card"].try_card_again(worker["_new_model"], worker["_adopt_model"])

    assert worker["_card"].device == "cuda" and worker["_voice_cache"] == {}


def test_a_state_computed_by_a_model_that_was_replaced_meanwhile_is_not_kept():
    worker = load_tts_worker_template({"_get_voice_state", "_adopt_model"})
    old, new = MagicMock(), MagicMock()

    def compute(_voice):
        worker["_adopt_model"](new)  # the model is replaced while the old one computes
        return "state of the old model"

    old.get_state_for_audio_prompt.side_effect = compute
    new.get_state_for_audio_prompt.return_value = "state of the new model"
    worker["_model"] = old

    assert worker["_get_voice_state"]("alba", old) == "state of the old model"  # its own render still gets it
    assert worker["_voice_cache"] == {}
    assert worker["_get_voice_state"]("alba", new) == "state of the new model"


def test_a_render_keeps_one_model_to_the_end_while_another_is_adopted():
    card, other = MagicMock(sample_rate=1), MagicMock(sample_rate=2)
    provide = {"_to_wav_bytes": lambda audio, rate: (audio, rate)}
    worker = load_tts_worker_template({"_run_synthesis", "_adopt_model"}, provide=provide)
    worker.update(_model=card)

    def state(_voice):
        worker["_adopt_model"](other)
        return "state of the first"

    card.get_state_for_audio_prompt.side_effect = state
    card.generate_audio.return_value = b"audio"

    assert worker["_run_synthesis"]("hi", "alba") == (b"audio", 1)
    card.generate_audio.assert_called_once_with("state of the first", "hi")
    other.generate_audio.assert_not_called()


def test_cloning_is_refused_by_the_model_that_would_render_it():
    model = MagicMock(has_voice_cloning=False)
    worker = load_tts_worker_template(
        {"_run_clone_synthesis", "CloningUnavailable"}, provide={"_read_reference": lambda path: None, "_model": model}
    )

    with pytest.raises(worker["CloningUnavailable"]):
        worker["_run_clone_synthesis"]("hi", "ref.wav")

    model.generate_audio.assert_not_called()


def test_a_voice_is_not_created_by_a_model_without_the_cloning_weights():
    model = MagicMock(has_voice_cloning=False)
    worker = load_tts_worker_template(
        {"_run_create_voice", "CloningUnavailable"}, provide={"_read_reference": lambda path: None, "_model": model}
    )

    with patch.dict("sys.modules", {"pocket_tts": MagicMock()}), pytest.raises(worker["CloningUnavailable"]):
        worker["_run_create_voice"]("Mine", "ref.wav")

    model.get_state_for_audio_prompt.assert_not_called()


def test_create_voice_says_not_available_without_the_cloning_weights():
    app = types.SimpleNamespace(post=lambda *_a, **_k: lambda route: route)

    def create(*_args):
        raise worker["CloningUnavailable"]()

    provide = {"app": app, "_model_loaded": True, "_parse_consent": lambda raw: None, "_run_create_voice": create}
    worker = load_tts_worker_template({"create_voice", "CloningUnavailable"}, provide=provide)
    upload = types.SimpleNamespace(read=AsyncMock(return_value=b"reference"), filename="ref.wav")

    with pytest.raises(worker["HTTPException"]) as refused:
        asyncio.run(worker["create_voice"]("Mine", upload, ""))

    assert refused.value.status_code == 503 and refused.value.detail == worker["CLONING_UNAVAILABLE_MESSAGE"]


def test_a_card_that_is_switched_off_is_not_used_at_start_nor_on_a_retry(monkeypatch):
    monkeypatch.setenv("TTS_FORCE_CPU", "true")
    device, now, model = _device(), [1000.0], MagicMock()
    placement = device.Placement(2048, 300, clock=lambda: now[0])

    placement.load(lambda: model)
    now[0] += 300
    placement.try_card_again(lambda: model, MagicMock())

    assert placement.device == "cpu" and "TTS_FORCE_CPU" in placement.note
    model.to.assert_not_called()


def test_a_card_that_refuses_the_model_again_costs_one_load_and_keeps_the_current_one():
    device, now, adopted = _device(), [1000.0], []
    placement = device.Placement(2048, 300, clock=lambda: now[0])
    placement.load(MagicMock)
    placement.fall_back(RuntimeError("CUDA out of memory"), placement.generation, MagicMock, adopted.append)
    model = MagicMock()
    model.to.side_effect = _OUT_OF_MEMORY
    load = MagicMock(return_value=model)

    now[0] += 300
    placement.try_card_again(load, adopted.append)

    assert load.call_count == 1 and len(adopted) == 1 and placement.device == "cpu"


def test_clone_voice_says_not_available_when_the_cloning_weights_are_not_loaded():
    app = types.SimpleNamespace(post=lambda *_a, **_k: lambda route: route)
    provide = {"app": app, "_model_loaded": True, "_hf_auth_ok": True, "_voice_cloning_loaded": False}
    worker = load_tts_worker_template({"clone_voice"}, provide=provide)

    with pytest.raises(worker["HTTPException"]) as refused:
        asyncio.run(worker["clone_voice"]("hi", MagicMock()))

    assert refused.value.status_code == 503


def test_clone_voice_says_not_available_when_the_model_that_renders_has_lost_cloning():
    """The check on arrival passes; the model in use when the render starts is another one."""
    app = types.SimpleNamespace(post=lambda *_a, **_k: lambda route: route)
    references = []

    def render(_text, path):
        references.append(Path(path))
        raise worker["CloningUnavailable"]()

    provide = {"app": app, "_model_loaded": True, "_hf_auth_ok": True, "_voice_cloning_loaded": True}
    worker = load_tts_worker_template({"clone_voice"}, provide={**provide, "_run_clone_synthesis": render})
    upload = types.SimpleNamespace(read=AsyncMock(return_value=b"reference"), filename="ref.wav")

    with pytest.raises(worker["HTTPException"]) as refused:
        asyncio.run(worker["clone_voice"]("hi", upload))

    assert refused.value.status_code == 503 and refused.value.detail == worker["CLONING_UNAVAILABLE_MESSAGE"]
    assert not references[0].exists()  # the temporary reference is removed


def test_a_half_moved_model_is_dropped_before_the_card_s_memory_is_given_back():
    device = _device()
    loaded, alive = [], []

    class _Model:
        def to(self, where):
            raise RuntimeError("CUDA out of memory")

    def load():
        model = _Model()
        loaded.append(weakref.ref(model))
        return model

    device.release_card = lambda: alive.append(loaded[0]() is not None)

    device.load_on_best_device(load, 2048)

    assert alive == [False]


@pytest.mark.parametrize(("rest", "waited", "device_after"), [(300, 299, "cpu"), (300, 300, "cuda"), (0, 9999, "cpu")])
def test_the_card_is_tried_again_after_it_has_rested(rest, waited, device_after):
    device, now, adopted = _device(), [1000.0], []
    placement = device.Placement(2048, rest, clock=lambda: now[0])
    placement.load(MagicMock)
    placement.fall_back(RuntimeError("CUDA out of memory"), placement.generation, MagicMock, adopted.append)
    assert placement.device == "cpu"

    now[0] += waited
    placement.try_card_again(MagicMock, adopted.append)

    assert placement.device == device_after
    assert len(adopted) == (2 if device_after == "cuda" else 1)


def test_a_model_that_does_not_say_it_can_clone_is_not_used_for_cloning():
    model = types.SimpleNamespace(config=None)
    worker = load_tts_worker_template(
        {"_adopt_model", "_run_clone_synthesis", "CloningUnavailable"},
        provide={"_read_reference": lambda path: None, "_to_wav_bytes": lambda audio, rate: audio},
    )

    worker["_adopt_model"](model)

    assert worker["_voice_cloning_loaded"] is False
    with pytest.raises(worker["CloningUnavailable"]):
        worker["_run_clone_synthesis"]("hi", "ref.wav")


def test_a_retry_that_finished_before_the_lock_was_taken_is_not_repeated():
    device, now, adopted = _device(), [1000.0], []
    placement = device.Placement(2048, 300, clock=lambda: now[0])
    placement.load(MagicMock)
    placement.fall_back(RuntimeError("CUDA out of memory"), placement.generation, MagicMock, adopted.append)
    load, lock = MagicMock(), placement._lock

    class _OtherRenderFirst:
        def acquire(self, blocking=True):
            placement._lock = lock  # the other render takes the real one and finishes its try
            placement.try_card_again(load, adopted.append)
            return lock.acquire(blocking=blocking)

        def release(self):
            lock.release()

    now[0] += 300
    placement._lock = _OtherRenderFirst()
    placement.try_card_again(load, adopted.append)

    assert load.call_count == 1 and placement.device == "cuda" and not lock.locked()


def _recording_route(route: str, provide: dict) -> dict:
    app = types.SimpleNamespace(post=lambda *_a, **_k: lambda handler: handler)
    base = {"app": app, "_model_loaded": True, "_hf_auth_ok": True, "_voice_cloning_loaded": True}
    return load_tts_worker_template({route}, provide={**base, **provide})


_ROUTES = [
    ("clone_voice", "_run_clone_synthesis", ("hi",)),
    ("create_voice", "_run_create_voice", ("name",)),
]


@pytest.mark.parametrize(("route", "work", "first"), _ROUTES, ids=["clone", "create"])
def test_a_request_cancelled_while_its_recording_is_written_leaves_no_file(monkeypatch, tmp_path, route, work, first):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    writing, go = threading.Event(), threading.Event()

    def held(make):
        def wrapper(*args, **kwargs):
            writing.set()
            assert go.wait(5)
            return make(*args, **kwargs)

        return wrapper

    worker = _recording_route(route, {work: lambda *_args: b"audio"})
    worker["tts_device"].tempfile = types.SimpleNamespace(
        mkstemp=held(tempfile.mkstemp), NamedTemporaryFile=held(tempfile.NamedTemporaryFile)
    )
    upload = types.SimpleNamespace(read=AsyncMock(return_value=b"reference"), filename="ref.wav")
    kwargs = {"consent": ""} if route == "create_voice" else {}

    async def cancel_during_the_write() -> None:
        request = asyncio.create_task(worker[route](*first, upload, **kwargs))
        assert await asyncio.to_thread(writing.wait, 5)
        request.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await request
        go.set()

    asyncio.run(cancel_during_the_write())  # returns once the worker thread has ended

    assert list(tmp_path.iterdir()) == []


def test_a_recording_that_cannot_be_written_leaves_no_file(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    use = MagicMock()

    with pytest.raises(TypeError):
        load_tts_device().with_temp_file("not bytes", ".wav", use)

    assert list(tmp_path.iterdir()) == []
    use.assert_not_called()
