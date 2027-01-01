# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaking rate of the speech worker (#23136): the deployed ``tts_stretch.py`` and the template's own code.

Only what is external is faked: ``torch.cat``, the tensor, the model and ``soundfile.write`` (stdlib ``wave``).
"""

import asyncio
import io
import math
import types
import wave
from unittest.mock import patch

import numpy as np
import pytest
from fastapi import HTTPException

from testkit.tts_worker_template import load_tts_stretch, load_tts_worker_template

_RATE_HZ = 24000
_TONE_HZ = 220.0


class _Samples:
    def __init__(self, samples):
        self.array = np.asarray(samples, dtype=np.float32)
        self.shape, self.ndim = self.array.shape, self.array.ndim

    def numpy(self):
        return self.array


def _tone(seconds: float, hz: float = _TONE_HZ) -> np.ndarray:
    return (0.5 * np.sin(2 * np.pi * hz * np.arange(int(_RATE_HZ * seconds)) / _RATE_HZ)).astype(np.float32)


def _wav_write(buf, data, rate, format=None, subtype=None):  # noqa: A002 -- soundfile's own parameter name
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((np.asarray(data) * 32767).astype("<i2").tobytes())


@pytest.fixture(autouse=True)
def _soundfile_as_wave():
    with patch.dict("sys.modules", {"soundfile": types.SimpleNamespace(write=_wav_write)}):
        yield


def _pcm(wav: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav)) as src:
        return np.frombuffer(src.readframes(src.getnframes()), dtype="<i2").astype(np.float32) / 32767


def _peak_hz(samples: np.ndarray) -> float:
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(samples.size), 1 << 19))
    return float(spectrum.argmax()) * _RATE_HZ / (1 << 19)


def _in_pieces(stretcher, samples: np.ndarray, size: int) -> np.ndarray:
    pieces = [stretcher.feed(samples[at : at + size]) for at in range(0, samples.size, size)]
    return np.concatenate([*pieces, stretcher.finish()])


@pytest.mark.parametrize("rate", [0.5, 0.8, 1.25, 2.0])
@pytest.mark.parametrize("hz", [90.0, _TONE_HZ])
def test_the_duration_changes_by_the_rate_and_the_pitch_stays(rate, hz):
    out = load_tts_stretch().time_stretched(_tone(2.0, hz), rate, _RATE_HZ)
    assert out.size == pytest.approx(2.0 * _RATE_HZ / rate, abs=1)
    assert _peak_hz(out) == pytest.approx(hz, abs=1.0)


@pytest.mark.parametrize("rate", [0.5, 1.3, 2.0])
@pytest.mark.parametrize("size", [160, 1920, 7680, 11111])
def test_fed_in_pieces_gives_the_samples_of_the_whole(rate, size):
    module, tone = load_tts_stretch(), _tone(1.5)
    whole = module.time_stretched(tone, rate, _RATE_HZ)
    np.testing.assert_allclose(_in_pieces(module.TimeStretcher(rate, _RATE_HZ), tone, size), whole, atol=1e-6)


@pytest.mark.parametrize("rate", [0.5, 0.75, 1.5, 2.0])
def test_there_is_no_click_and_no_silence_anywhere(rate):
    tone = _tone(1.5)
    out = load_tts_stretch().time_stretched(tone, rate, _RATE_HZ)
    assert np.abs(np.diff(out)).max() <= 1.3 * np.abs(np.diff(tone)).max()
    levels = [np.sqrt(np.mean(out[at : at + 720] ** 2)) for at in range(0, out.size - 720, 360)]
    assert min(levels) > 0.2  # the tone's own level is 0.35


def test_the_first_piece_gives_audio_at_once_and_the_end_is_the_input_s_end():
    module, tone = load_tts_stretch(), _tone(1.0)
    stretcher = module.TimeStretcher(1.5, _RATE_HZ)
    first = stretcher.feed(tone[:1920])
    assert first.size > 0 and first[0] == tone[0]  # no lead-in silence, no fade
    assert stretcher.finish()[-1] == pytest.approx(tone[1919], abs=1e-6)


@pytest.mark.parametrize("length", [0, 1, 719])
def test_input_under_one_frame_is_returned_as_it_is(length):
    out = load_tts_stretch().time_stretched(_tone(1.0)[:length], 2.0, _RATE_HZ)
    np.testing.assert_array_equal(out, _tone(1.0)[:length])


@pytest.mark.parametrize(
    ("asked", "offered"), [((0.5, 2.0), (0.5, 2.0)), ((0.1, 9.0), (0.5, 2.0)), ((1.5, 0.5), (1.0, 1.0))]
)
def test_the_offered_rates_stay_inside_what_the_method_holds_for(asked, offered):
    assert load_tts_stretch().offered_rates(*asked) == offered


def _route_worker(name: str, seen: list) -> dict:
    def run(text, voice_id, rate=None):
        seen.append(rate)
        return b"RIFF"

    return load_tts_worker_template(
        {name, "TTS_RATE_MIN", "TTS_RATE_MAX"},
        provide={
            "app": types.SimpleNamespace(post=lambda *_a, **_k: (lambda handler: handler)),
            "_model_loaded": True,
            "_run_synthesis": run,
            "_resolve_leased": lambda voice_id: None,
            "_stream_synthesis_async": None,
        },
    )


@pytest.mark.parametrize("route", ["synthesize", "synthesize_stream"])
@pytest.mark.parametrize("rate", [0.49, 2.01, 0.0, -1.0, math.nan, math.inf])
def test_a_rate_outside_the_bounds_is_a_coded_422(route, rate):
    seen: list = []
    worker = _route_worker(route, seen)
    extra = {"stream_end": "1"} if route == "synthesize_stream" else {}
    with pytest.raises(HTTPException) as refused:
        asyncio.run(worker[route](text="hi", voice_id="alba", rate=rate, **extra))
    assert refused.value.status_code == 422 and refused.value.detail["code"] == "voice.rate_out_of_range"
    assert seen == []


@pytest.mark.parametrize(("rate", "header"), [(None, None), (0.5, "0.5"), (1.0, "1.0"), (2.0, "2.0")])
def test_the_routes_say_that_they_applied_a_rate(rate, header):
    seen: list = []
    blob = asyncio.run(_route_worker("synthesize", seen)["synthesize"](text="hi", voice_id="alba", rate=rate))
    stream_route = _route_worker("synthesize_stream", seen)["synthesize_stream"]
    stream = asyncio.run(stream_route(text="hi", voice_id="alba", stream_end="1", rate=rate))
    assert blob.headers.get("X-TTS-Rate") == header and stream.headers.get("X-TTS-Rate") == header
    assert seen == [rate]


def _render_worker(names: set, **provide) -> dict:
    torch = types.SimpleNamespace(cat=lambda frames, dim=0: _Samples(np.concatenate([f.array for f in frames])))
    return load_tts_worker_template(names, provide={"torch": torch, "TTS_WATERMARK": False, **provide})


def _frames(tone: np.ndarray) -> list:
    return [_Samples(tone[at : at + 1920]) for at in range(0, tone.size, 1920)]


def test_without_a_rate_the_bytes_are_today_s_and_no_stretch_code_runs():
    tone = _tone(1.0)
    never = types.SimpleNamespace(offered_rates=load_tts_stretch().offered_rates)  # anything else would raise
    worker = _render_worker({"_rated_wav", "_batched_wav_chunks"}, tts_stretch=never)
    expected = io.BytesIO()
    _wav_write(expected, tone * (0.9 / np.abs(tone).max()), _RATE_HZ)
    assert worker["_rated_wav"](_Samples(tone), _RATE_HZ, None) == expected.getvalue()
    chunks = list(worker["_batched_wav_chunks"](_frames(tone), _RATE_HZ, None))
    for number, chunk in enumerate(chunks):
        plain = io.BytesIO()
        _wav_write(plain, np.clip(tone[number * 7680 : (number + 1) * 7680] * 0.5, -1, 1), _RATE_HZ)
        assert chunk == plain.getvalue()
    assert len(chunks) == 4


@pytest.mark.parametrize("rate", [0.5, 1.5, 2.0])
@pytest.mark.parametrize("seconds", [0.96, 1.0], ids=["ends-on-a-batch", "ends-inside-a-batch"])
def test_the_streamed_chunks_join_into_the_whole_stretch(rate, seconds):
    tone = _tone(seconds)
    worker = _render_worker({"_batched_wav_chunks"})
    joined = np.concatenate([_pcm(c) for c in worker["_batched_wav_chunks"](_frames(tone), _RATE_HZ, None, rate)])
    whole = load_tts_stretch().time_stretched(tone, rate, _RATE_HZ) * 0.5
    np.testing.assert_allclose(joined, whole, atol=2 / 32767)


def test_a_model_without_any_sound_gives_no_chunk_with_a_rate_either():
    """The backend reports a stream without chunks; an empty WAV would hide it."""
    worker = _render_worker({"_batched_wav_chunks"})
    assert list(worker["_batched_wav_chunks"](iter([]), _RATE_HZ, None, 1.5)) == []


def test_the_first_chunk_needs_no_more_frames_than_without_a_rate():
    taken: list = []

    def frames():
        for number, frame in enumerate(_frames(_tone(2.0))):
            taken.append(number)
            yield frame

    worker = _render_worker({"_batched_wav_chunks"})
    for rate in (None, 2.0):
        taken.clear()
        next(worker["_batched_wav_chunks"](frames(), _RATE_HZ, None, rate))
        assert len(taken) == 4


@pytest.mark.parametrize("fixed_scale", [None, 0.5], ids=["whole", "stream"])
def test_the_watermark_goes_into_the_stretched_audio(fixed_scale):
    marked: list = []

    def watermarked(audio, sample_rate, mode):
        marked.append(audio.size)
        return audio

    worker = _render_worker({"_rated_wav", "_batched_wav_chunks"}, TTS_WATERMARK=True, _watermarked=watermarked)
    if fixed_scale is None:
        out = [worker["_rated_wav"](_Samples(_tone(1.0)), _RATE_HZ, 2.0)]
    else:
        out = list(worker["_batched_wav_chunks"](_frames(_tone(1.0)), _RATE_HZ, None, 2.0))
    assert marked == [_pcm(chunk).size for chunk in out]
    assert sum(marked) == _RATE_HZ // 2
