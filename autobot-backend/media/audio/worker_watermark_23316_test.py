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
import importlib.abc
import importlib.util
import logging
import os
import sys
import types
from pathlib import Path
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


def _worker_namespace(enabled: bool, load_module):
    return load_tts_worker_template(
        {"_preload_watermark"},
        provide={"TTS_WATERMARK": enabled, "_load_watermark_module": load_module, "logger": logging.getLogger("t")},
    )


def test_startup_preloads_weights_and_generator_when_the_switch_is_on():
    calls: list = []
    module = types.SimpleNamespace(
        GENERATOR_FILE="generator.pth",
        ensure_weights=lambda names: calls.append(("weights", names)),
        load_watermarker=lambda: calls.append("generator"),
    )
    _worker_namespace(True, lambda: module)["_preload_watermark"]()
    assert calls == [("weights", ("generator.pth",)), "generator"], "only the generator; the detector is diagnostic"


def test_startup_loads_nothing_when_the_switch_is_off():
    def _forbidden():
        raise AssertionError("the watermark module must not load while the switch is off")

    _worker_namespace(False, _forbidden)["_preload_watermark"]()


def test_a_preload_failure_is_logged_with_its_cause_and_stops_startup(caplog):
    def _broken():
        raise ImportError("No module named 'audioseal'")

    module = types.SimpleNamespace(GENERATOR_FILE="g", ensure_weights=lambda names: None, load_watermarker=_broken)
    with caplog.at_level(logging.ERROR, logger="t"), pytest.raises(ImportError, match="audioseal"):
        _worker_namespace(True, lambda: module)["_preload_watermark"]()
    assert "refusing to start" in caplog.text and "audioseal" in caplog.text


# --- tts-watermark.py.j2: weights are verified before AudioSeal loads them ------------------------------------

_FRAME = 6000  # the stub generator, like the real one, refuses input shorter than a regular 250 ms chunk


class _Tensor:
    def __init__(self, array):
        self.array = array

    def reshape(self, *shape):
        return _Tensor(self.array.reshape(*shape))

    def cpu(self):
        return self

    def numpy(self):
        return self.array


def _generator(x, sample_rate):
    if x.array.shape[-1] < _FRAME:
        raise ValueError("input shorter than one frame")
    return _Tensor(x.array + np.float32(0.5))


def _require_nbits(path, nbits) -> None:
    # audioseal 0.2.2 reads no model card for a local file, so the message size must come from the caller.
    if Path(path).is_file() and nbits is None:
        raise ValueError("Missing mandatory value: nbits")


class _AudioSealStandIn:
    """``audioseal.AudioSeal``: records what each loader was given."""

    def __init__(self) -> None:
        self.loaded: list[tuple[str, bytes]] = []
        self.generators: list[tuple[str, int]] = []
        self.detectors: list[tuple[str, int]] = []

    def load_generator(self, path, nbits=None):
        _require_nbits(path, nbits)
        self.generators.append((Path(path).name, nbits))
        self.loaded.append((path, Path(path).read_bytes()))  # what the library sees at load time
        return _generator

    def load_detector(self, path, nbits=None):
        _require_nbits(path, nbits)
        self.detectors.append((Path(path).name, nbits))
        return object()


class _LibraryImport(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Import hook serving the ``audioseal`` stand-in; notes ``NO_TORCH_COMPILE`` each time it is really imported."""

    def __init__(self, audioseal: _AudioSealStandIn) -> None:
        self.audioseal = audioseal
        self.at_import: list[str | None] = []

    def find_spec(self, fullname, path=None, target=None):
        return importlib.util.spec_from_loader(fullname, self) if fullname == "audioseal" else None

    def exec_module(self, module) -> None:
        self.at_import.append(os.environ.get("NO_TORCH_COMPILE"))
        module.AudioSeal = self.audioseal


def _watch_audioseal_import(monkeypatch) -> _LibraryImport:
    """Install the hook with the library not yet imported; monkeypatch undoes all of it, also after a failure."""
    hook = _LibraryImport(_AudioSealStandIn())
    # Set then removed, so that teardown restores both as they were: the loader sets the variable, the import
    # adds the module.
    monkeypatch.setenv("NO_TORCH_COMPILE", "x")
    monkeypatch.delenv("NO_TORCH_COMPILE")
    monkeypatch.setitem(sys.modules, "audioseal", None)
    monkeypatch.delitem(sys.modules, "audioseal")
    monkeypatch.setattr(sys, "meta_path", [hook, *sys.meta_path])
    return hook


def _exec_watermark_template() -> types.ModuleType:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)  # nosec B701
    source = env.from_string((_TEMPLATES / "tts-watermark.py.j2").read_text(encoding="utf-8"))
    module = types.ModuleType("tts_watermark_under_test")
    exec(compile(source.render(), "tts-watermark.py", "exec"), module.__dict__)  # nosec B102  # our own template
    return module


@pytest.fixture
def watermark_module(tmp_path, monkeypatch):
    weights = {name: tmp_path / name for name in ("generator_base.pth", "detector_base.pth")}
    for path in weights.values():
        path.write_bytes(b"weights:" + path.name.encode())
    downloads: list[dict] = []

    def _download(**kwargs):
        downloads.append(kwargs)
        return str(weights[kwargs["filename"]])

    torch = types.SimpleNamespace(from_numpy=_Tensor, no_grad=contextlib.nullcontext)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(hf_hub_download=_download))
    hook = _watch_audioseal_import(monkeypatch)  # before the module runs: an import at its top is seen too
    library = hook.audioseal
    return types.SimpleNamespace(
        module=_exec_watermark_template(),
        weights=weights,
        downloads=downloads,
        at_import=hook.at_import,
        loaded=library.loaded,
        generators=library.generators,
        detectors=library.detectors,
    )


def _trust_the_files(w) -> None:
    w.module.AUDIOSEAL_DIGESTS.update({n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in w.weights.items()})


def test_a_sha256_mismatch_fails_closed_and_audioseal_never_loads(watermark_module):
    w = watermark_module  # the pinned digests do not match the stand-in files
    with pytest.raises(RuntimeError, match="sha256"):
        w.module.load_watermarker()
    with pytest.raises(RuntimeError, match="sha256"):
        w.module.ensure_weights(("generator_base.pth",))
    assert w.loaded == [] and w.module._generator is None


def test_verified_weights_load_from_the_hashed_bytes_in_a_private_copy_then_it_is_removed(watermark_module):
    w = watermark_module
    _trust_the_files(w)

    marked, elapsed_ms = w.module.watermark(np.zeros(_FRAME, dtype=np.float32), _RATE)

    assert {d["revision"] for d in w.downloads} == {w.module.AUDIOSEAL_REVISION}
    assert {d["repo_id"] for d in w.downloads} == {"facebook/audioseal"}
    assert all("cache_dir" not in d for d in w.downloads), "the default HuggingFace cache (HF_HOME), one layout"
    ((path, seen),) = w.loaded
    assert seen == w.weights["generator_base.pth"].read_bytes()
    assert Path(path) != w.weights["generator_base.pth"] and not Path(path).exists()
    np.testing.assert_allclose(marked, 0.5)
    assert marked.dtype == np.float32 and elapsed_ms >= 0


def test_the_generator_is_loaded_from_its_verified_file_with_the_message_size(watermark_module):
    w = watermark_module
    _trust_the_files(w)

    w.module.load_watermarker()

    assert w.generators == [("generator_base.pth", 16)]


def test_the_detector_is_loaded_from_its_verified_file_with_the_message_size(watermark_module):
    w = watermark_module
    _trust_the_files(w)

    w.module.load_detector()

    assert w.detectors == [("detector_base.pth", 16)]


def test_audioseal_is_imported_with_torch_compile_off(watermark_module):
    w = watermark_module
    _trust_the_files(w)
    assert w.at_import == [], "executing the module must not import the library"

    w.module.load_watermarker()

    assert w.at_import == ["1"], "set before the first import: the library reads it then"


def test_the_preload_verifies_only_what_it_is_given_and_the_loader_reuses_it(watermark_module):
    w = watermark_module
    _trust_the_files(w)

    w.module.ensure_weights(("generator_base.pth",))
    w.module.load_watermarker()

    assert [d["filename"] for d in w.downloads] == ["generator_base.pth"], "fetched and hashed once, no detector"
    ((_, seen),) = w.loaded
    assert seen == w.weights["generator_base.pth"].read_bytes()
    assert w.module._verified == {}, "the handed-over bytes are released"


def test_once_loaded_a_chunk_takes_no_lock(watermark_module):
    w = watermark_module
    _trust_the_files(w)
    w.module.load_watermarker()

    class _Forbidden:
        def __enter__(self):
            raise AssertionError("the per-chunk path must not take the load lock")

        def __exit__(self, *_exc):
            return False

    w.module._lock = _Forbidden()
    w.module.watermark(np.zeros(_FRAME, dtype=np.float32), _RATE)
    assert len(w.loaded) == 1, "the generator loads once"


@pytest.mark.parametrize("frames", [0, 1, 100, _FRAME - 1, _FRAME, _FRAME + 1])
def test_watermark_preserves_the_length_exactly_for_any_chunk_size(watermark_module, frames):
    """Under 0.25 s the input is padded for the generator and trimmed back; a longer one is untouched."""
    w = watermark_module
    _trust_the_files(w)

    marked, _ = w.module.watermark(np.full(frames, 0.25, dtype=np.float32), _RATE)

    assert marked.shape == (frames,) and marked.dtype == np.float32
    np.testing.assert_allclose(marked, 0.75)


def test_an_empty_chunk_is_returned_without_loading_the_generator(watermark_module, monkeypatch):
    def _must_not_load():
        raise AssertionError("an empty chunk must not load or run the generator")

    monkeypatch.setattr(watermark_module.module, "load_watermarker", _must_not_load)
    marked, elapsed = watermark_module.module.watermark(np.zeros(0, dtype=np.float32), _RATE)
    assert marked.shape == (0,) and marked.dtype == np.float32 and elapsed == 0.0
