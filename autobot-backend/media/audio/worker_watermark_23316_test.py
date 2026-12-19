# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The TTS worker's optional AudioSeal watermark (#23316).

The worker's own code runs, loaded out of ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363), and the
standalone ``tts-watermark.py.j2`` is rendered and executed. Only the heavy externals are stubbed: ``audioseal``,
``torch``, ``huggingface_hub`` and ``soundfile``; none of the real ones is imported.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import sys
import types
from unittest.mock import patch

import jinja2
import numpy as np
import pytest

from autobot_shared.paths import project_root
from testkit.tts_worker_template import load_tts_worker_template

_TEMPLATES = project_root() / "autobot-slm-backend/ansible/roles/tts-worker/templates"
_RATE = 24000
_SAMPLES = np.array([0.0, 0.5, -0.25, 0.1], dtype=np.float32)


class _Audio:
    """The worker's torch tensor: only ``.numpy()`` is read."""

    def numpy(self):
        return _SAMPLES.copy()


class _Marker:
    """The watermark module the worker loads beside itself."""

    def __init__(self) -> None:
        self.calls: list[tuple[np.ndarray, int]] = []

    def watermark(self, samples, sample_rate):
        self.calls.append((samples.copy(), sample_rate))
        return samples + np.float32(0.01), 1.5


def _soundfile(written: list):
    def _write(buf, audio, _rate, **_kwargs):
        written.append(audio.copy())
        buf.write(b"RIFF")

    return types.SimpleNamespace(write=_write)


def _convert(enabled: bool, load_module, fixed_scale=None) -> tuple[bytes, list]:
    written: list = []
    worker = load_tts_worker_template(
        {"_to_wav_bytes"},
        provide={
            "TTS_WATERMARK": enabled,
            "_load_watermark_module": load_module,
            "logger": logging.getLogger("tts-worker"),
        },
    )
    with patch.dict(sys.modules, {"soundfile": _soundfile(written)}):
        return worker["_to_wav_bytes"](_Audio(), _RATE, fixed_scale=fixed_scale), written


def test_watermark_off_never_loads_the_module_and_changes_nothing():
    def _forbidden():
        raise AssertionError("the watermark module must not load while the switch is off")

    off, written_off = _convert(False, _forbidden)
    plain, written_plain = _convert(False, _Marker)

    assert off == plain == b"RIFF"
    np.testing.assert_array_equal(written_off[0], written_plain[0])
    np.testing.assert_allclose(written_off[0], _SAMPLES * (0.9 / 0.5))  # the unchanged whole-utterance normalisation


@pytest.mark.parametrize(("fixed_scale", "mode"), [(None, "blocking"), (1.0, "chunk")])
def test_watermark_on_marks_the_samples_and_logs_its_cost(caplog, fixed_scale, mode):
    marker = _Marker()
    with caplog.at_level(logging.INFO, logger="tts-worker"):
        _, written = _convert(True, lambda: marker, fixed_scale)

    ((seen, rate),) = marker.calls
    assert rate == _RATE and seen.shape == _SAMPLES.shape
    np.testing.assert_allclose(written[0], np.clip(seen + 0.01, -1.0, 1.0), atol=1e-6)
    assert f"watermark_ms=1.5 audio_ms=0 mode={mode}" in caplog.text  # 4 samples at 24 kHz is 0.17 ms


# --- tts-watermark.py.j2: weights are verified before AudioSeal loads them ------------------------------------


class _Tensor:
    def __init__(self, array):
        self.array = array

    def reshape(self, *shape):
        return _Tensor(self.array.reshape(*shape))

    def cpu(self):
        return self

    def numpy(self):
        return self.array


@pytest.fixture
def watermark_module(tmp_path, monkeypatch):
    weights = {name: tmp_path / name for name in ("generator_base.pth", "detector_base.pth")}
    for path in weights.values():
        path.write_bytes(b"weights:" + path.name.encode())
    loaded: list[str] = []

    class _AudioSeal:
        @staticmethod
        def load_generator(path):
            loaded.append(path)
            return lambda x, sample_rate: _Tensor(x.array + np.float32(0.5))

    downloads: list[dict] = []

    def _download(**kwargs):
        downloads.append(kwargs)
        return str(weights[kwargs["filename"]])

    torch = types.SimpleNamespace(from_numpy=_Tensor, no_grad=contextlib.nullcontext)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "audioseal", types.SimpleNamespace(AudioSeal=_AudioSeal))
    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(hf_hub_download=_download))
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)  # nosec B701
    source = env.from_string((_TEMPLATES / "tts-watermark.py.j2").read_text(encoding="utf-8"))
    module = types.ModuleType("tts_watermark_under_test")
    code = compile(source.render(tts_models_dir=str(tmp_path)), "tts-watermark.py", "exec")
    exec(code, module.__dict__)  # nosec B102 - our own repo template
    return types.SimpleNamespace(module=module, weights=weights, loaded=loaded, downloads=downloads)


def _trust_the_files(w) -> None:
    w.module.AUDIOSEAL_DIGESTS.update({n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in w.weights.items()})


def test_a_sha256_mismatch_fails_closed_and_audioseal_never_loads(watermark_module):
    w = watermark_module  # the pinned digests do not match the stand-in files
    with pytest.raises(RuntimeError, match="sha256"):
        w.module.load_watermarker()
    assert w.loaded == [] and w.module._generator is None


def test_verified_weights_are_fetched_at_the_pinned_revision_and_loaded_from_the_local_path(watermark_module):
    w = watermark_module
    _trust_the_files(w)

    marked, elapsed_ms = w.module.watermark(_SAMPLES, _RATE)

    assert {d["revision"] for d in w.downloads} == {w.module.AUDIOSEAL_REVISION}
    assert {d["repo_id"] for d in w.downloads} == {"facebook/audioseal"}
    assert w.loaded == [str(w.weights["generator_base.pth"])]
    np.testing.assert_allclose(marked, _SAMPLES + 0.5)
    assert marked.dtype == np.float32 and elapsed_ms >= 0
    w.module.watermark(_SAMPLES, _RATE)
    assert len(w.loaded) == 1, "the generator loads once"
