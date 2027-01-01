# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for TTS worker streaming (#12501): batching, fixed-scale WAV output, and the
blocking-generator -> async bridge.

These run the worker's OWN ``_to_wav_bytes``, ``_run_synthesis_stream`` and ``_stream_synthesis_async``,
loaded from ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363); there is no second definition of
a helper or of ``_STREAM_CHUNK_MS`` / ``_STREAM_FIXED_SCALE`` here. Only what is external is faked: ``torch.cat``, the
model (it yields frames and has a sample rate) and ``soundfile.write`` (stdlib ``wave`` instead). The model is
never loaded.
"""

import array
import asyncio
import io
import threading
import time
import types
import wave
from unittest.mock import patch

import numpy as np
import pytest

from testkit.tts_worker_template import load_tts_worker_template, loader_with_edit

SAMPLE_RATE = 24000


class _Tensor:
    """The slice of ``torch.Tensor`` the worker reads: ``shape`` and ``numpy()``."""

    def __init__(self, samples):
        self.array = np.asarray(samples, dtype=np.float32)

    @property
    def shape(self):
        return self.array.shape

    def numpy(self):
        return self.array


def _cat(frames, dim=0):
    return _Tensor(np.concatenate([f.array for f in frames]))


def _sf_write(buf, data, rate, format=None, subtype=None):  # noqa: A002 -- soundfile's own parameter name
    pcm = array.array("h", (np.asarray(data) * 32767).astype(np.int16).tolist())
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())


@pytest.fixture(autouse=True)
def _fake_soundfile():
    with patch.dict("sys.modules", {"soundfile": types.SimpleNamespace(write=_sf_write)}):
        yield


def _worker(frames, *, transform=None):
    """The template's streaming code over a model whose ``generate_audio_stream`` yields ``frames()``."""
    model = types.SimpleNamespace(sample_rate=SAMPLE_RATE, generate_audio_stream=lambda state, text: frames())
    names = {
        "_to_wav_bytes",
        "_run_synthesis_stream",
        "_stream_synthesis_async",
        "_STREAM_CHUNK_MS",
        "_STREAM_FIXED_SCALE",
    }
    torch = types.SimpleNamespace(cat=_cat)
    provide = {"_model": model, "_get_voice_state": lambda voice_id, model: "state", "torch": torch}
    return load_tts_worker_template(names, provide=provide, transform=transform)


def _wav_ms(chunk: bytes) -> float:
    with wave.open(io.BytesIO(chunk)) as wf:
        return 1000 * wf.getnframes() / wf.getframerate()


def _frames(count: int, size: int = 480, value: float = 0.1):
    return lambda: (_Tensor([value] * size) for _ in range(count))


class TestTemplateConstants:
    def test_the_locked_values_are_pinned(self):
        """Both carry 'do not change without re-measuring' comments in the template."""
        worker = _worker(_frames(0))
        assert (worker["_STREAM_CHUNK_MS"], worker["_STREAM_FIXED_SCALE"]) == (250, 0.5)


class TestSynthesisStreamBatching:
    def test_batches_into_multiple_chunks_at_target_duration(self):
        worker = _worker(_frames(24, size=500))  # 12 frames of 500 = 6000 samples = one 250 ms batch
        chunks = list(worker["_run_synthesis_stream"]("hi", "alba"))
        assert len(chunks) == 2
        assert all(_wav_ms(c) >= worker["_STREAM_CHUNK_MS"] for c in chunks)

    def test_flushes_final_partial_batch(self):
        worker = _worker(_frames(5))  # 2400 samples < 6000
        chunks = list(worker["_run_synthesis_stream"]("hi", "alba"))
        assert len(chunks) == 1
        with wave.open(io.BytesIO(chunks[0])) as wf:
            assert wf.getnframes() == 5 * 480

    def test_first_chunk_emitted_without_consuming_a_full_utterance(self):
        consumed = []

        def very_long():
            for i in range(10_000):
                consumed.append(i)
                yield _Tensor([0.1] * 480)

        gen = _worker(very_long)["_run_synthesis_stream"]("hi", "alba")
        first_chunk = next(gen)
        assert len(consumed) < 20 and isinstance(first_chunk, bytes)
        gen.close()

    def test_a_changed_chunk_target_changes_the_batching(self):
        """Instrument check (#21363): editing the TEMPLATE changes what these tests see."""
        worker = _worker(
            _frames(24, size=500), transform=lambda s: s.replace("_STREAM_CHUNK_MS = 250", "_STREAM_CHUNK_MS = 500")
        )
        assert len(list(worker["_run_synthesis_stream"]("hi", "alba"))) == 1


class TestFixedScaleWavOutput:
    def test_produces_parseable_wav_with_correct_format(self):
        worker = _worker(_frames(0))
        wav_bytes = worker["_to_wav_bytes"](
            _Tensor([0.1, -0.2, 0.3, -0.4, 0.05]), SAMPLE_RATE, fixed_scale=worker["_STREAM_FIXED_SCALE"]
        )
        with wave.open(io.BytesIO(wav_bytes)) as wf:
            assert (wf.getframerate(), wf.getnchannels(), wf.getsampwidth(), wf.getnframes()) == (SAMPLE_RATE, 1, 2, 5)

    def test_out_of_range_raw_samples_are_clipped_not_wrapped(self):
        """3.0 * 0.5 = 1.5 must clip to +1.0, not wrap the int16."""
        worker = _worker(_frames(0))
        wav_bytes = worker["_to_wav_bytes"](
            _Tensor([3.0, -3.0, 0.1]), SAMPLE_RATE, fixed_scale=worker["_STREAM_FIXED_SCALE"]
        )
        with wave.open(io.BytesIO(wav_bytes)) as wf:
            pcm = array.array("h")
            pcm.frombytes(wf.readframes(wf.getnframes()))
        assert pcm[0] > 30000 and pcm[1] < -30000

    def test_the_whole_utterance_path_still_normalises_to_ninety_percent_of_its_peak(self):
        """Contrast: no ``fixed_scale`` is the per-signal peak path (#1394), a different rule."""
        worker = _worker(_frames(0))
        wav_bytes = worker["_to_wav_bytes"](_Tensor([0.1, -0.2]), SAMPLE_RATE)
        with wave.open(io.BytesIO(wav_bytes)) as wf:
            pcm = array.array("h")
            pcm.frombytes(wf.readframes(wf.getnframes()))
        assert abs(pcm[1]) == pytest.approx(0.9 * 32767, abs=2)


class TestStreamSynthesisAsyncBridge:
    @pytest.mark.asyncio
    async def test_yields_chunks_in_order(self):
        worker = _worker(_frames(24, size=500))
        received = [c async for c in worker["_stream_synthesis_async"]("hi", "alba")]
        assert len(received) == 2 and all(isinstance(c, bytes) for c in received)

    @pytest.mark.asyncio
    async def test_event_loop_keeps_making_progress_during_blocking_synthesis(self):
        def slow_frames():
            for _ in range(60):
                time.sleep(0.01)  # blocking model inference
                yield _Tensor([0.1] * 500)

        heartbeats = []

        async def heartbeat() -> None:
            for _ in range(10):
                await asyncio.sleep(0.02)
                heartbeats.append(time.monotonic())

        task = asyncio.create_task(heartbeat())
        received = [c async for c in _worker(slow_frames)["_stream_synthesis_async"]("hi", "alba")]
        await task
        assert received and len(heartbeats) >= 5

    @pytest.mark.asyncio
    async def test_exception_in_generator_propagates_to_consumer(self):
        def failing():
            yield _Tensor([0.1] * 6000)
            raise RuntimeError("model exploded")

        received = []
        with pytest.raises(RuntimeError, match="model exploded"):
            async for chunk in _worker(failing)["_stream_synthesis_async"]("hi", "alba"):
                received.append(chunk)
        assert len(received) == 1


class TestCooperativeCancellation:
    def test_run_synthesis_stream_breaks_out_when_cancel_flag_set(self):
        cancel_flag = threading.Event()
        consumed = []

        def many_frames():
            for i in range(10_000):
                consumed.append(i)
                yield _Tensor([0.1] * 480)
                if i == 5:
                    cancel_flag.set()  # barge-in after frame 5

        chunks = list(_worker(many_frames)["_run_synthesis_stream"]("hi", "alba", cancel_flag=cancel_flag))
        assert len(consumed) < 20 and len(chunks) <= 1

    @pytest.mark.asyncio
    async def test_async_bridge_barge_in_stops_worker_thread_early(self):
        consumed = []

        def slow_long_frames():
            for i in range(10_000):
                consumed.append(i)
                time.sleep(0.001)
                yield _Tensor([0.1] * 480)

        gen = _worker(slow_long_frames)["_stream_synthesis_async"]("hi", "alba")
        first_chunk = await gen.__anext__()
        await gen.aclose()  # the consumer stops early
        assert isinstance(first_chunk, bytes) and len(consumed) < 100

    @pytest.mark.asyncio
    async def test_async_bridge_sets_cancel_flag_before_awaiting_producer(self):
        """The worker thread observes the cancel flag set when the consumer closes early (#12501)."""
        observed = {}
        worker = _worker(_frames(0))
        real_run = worker["_run_synthesis_stream"]

        def run_and_report(text, voice_id, cancel_flag=None, rate=None):
            for chunk in real_run(text, voice_id, cancel_flag=cancel_flag):
                yield chunk
                time.sleep(0.03)  # let the consumer receive it and aclose() first
                observed["was_set"] = cancel_flag.is_set()

        worker["_run_synthesis_stream"] = run_and_report
        worker["_model"].generate_audio_stream = lambda state, text: (_Tensor([0.1] * 6000) for _ in range(3))
        gen = worker["_stream_synthesis_async"]("hi", "alba")
        await gen.__anext__()
        await gen.aclose()
        assert observed.get("was_set") is True


def test_a_changed_chunk_target_makes_the_batching_check_fail(monkeypatch):
    """#21363: the check above, run against an edited template, does not pass."""
    edited = loader_with_edit("_STREAM_CHUNK_MS = 250", "_STREAM_CHUNK_MS = 500")
    monkeypatch.setitem(globals(), "load_tts_worker_template", edited)

    with pytest.raises(AssertionError):
        TestSynthesisStreamBatching().test_batches_into_multiple_chunks_at_target_duration()
