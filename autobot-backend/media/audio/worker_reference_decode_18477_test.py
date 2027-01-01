# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The TTS worker answers an undecodable reference with the coded 422, and only a decode failure gets it (#18477).

The worker's own code runs, loaded out of ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363). Only
pocket_tts, an external library, is faked: ``_fake_audio_read`` follows pocket_tts 3.3.0's
``pocket_tts/data/audio.py:audio_read``, which opens a ``.wav`` with stdlib ``wave.open``.
"""

from __future__ import annotations

import io
import types
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from media.audio.reference_wav import UNSUPPORTED_AUDIO_CODE
from testkit.tts_worker_template import load_tts_worker_template

_TEMPLATE = (
    Path(__file__).resolve().parents[3] / "autobot-slm-backend/ansible/roles/tts-worker/templates/tts-worker.py.j2"
)
_GARBAGE = (b"this is not audio at all, not even close", b"x")  # no RIFF header; too short to hold one


def _fake_audio_read(filepath):
    with wave.open(str(filepath), "rb") as wav_file:
        return np.frombuffer(wav_file.readframes(-1), dtype=np.int16), wav_file.getframerate()


def _pocket_tts(audio_read=_fake_audio_read) -> dict:
    audio = types.SimpleNamespace(audio_read=audio_read)
    data = types.SimpleNamespace(audio=audio)
    return {
        "pocket_tts": types.SimpleNamespace(data=data, export_model_state=None),
        "pocket_tts.data": data,
        "pocket_tts.data.audio": audio,
    }


def _raising(error: BaseException):
    def audio_read(filepath):
        raise error

    return audio_read


def _wav(path: Path) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x01" * 800)
    path.write_bytes(buf.getvalue())
    return str(path)


class _Model:
    """Stands in for pocket_tts's ``TTSModel``; its prompt encoding fails as a truncated checkpoint would."""

    has_voice_cloning = True

    def __init__(self):
        self.prompted = []

    def get_state_for_audio_prompt(self, audio_path):
        self.prompted.append(audio_path)
        raise EOFError("Ran out of input")  # model-side: must stay a 500, never the client's 422


def _worker(names, model=None) -> dict:
    return load_tts_worker_template(set(names), provide={"_model": model or _Model()})


def test_garbage_bytes_named_wav_fail_in_the_reader_and_never_reach_the_model(tmp_path):
    """The backend always sends ``ref.wav``: ``wave`` raises ``wave.Error`` or ``EOFError`` for it."""
    model = _Model()
    ns = _worker({"_run_create_voice", "_run_clone_synthesis", "UndecodableReference"}, model)
    for garbage in _GARBAGE:
        ref = tmp_path / "ref.wav"
        ref.write_bytes(garbage)
        with patch.dict("sys.modules", _pocket_tts()):
            for run, first in ((ns["_run_create_voice"], "n"), (ns["_run_clone_synthesis"], "t")):
                with pytest.raises(ns["UndecodableReference"]) as caught:
                    run(first, str(ref))
                assert isinstance(caught.value.__cause__, (wave.Error, EOFError)), garbage
                assert str(tmp_path) not in str(caught.value)  # it carries the error's type, never its path
    assert model.prompted == []


def test_an_eoferror_after_the_reference_decoded_stays_the_model_failure_not_the_422(tmp_path):
    """The narrowing: the same ``EOFError`` class is the client's file only when the reader raised it."""
    model = _Model()
    ns = _worker({"_run_create_voice", "UndecodableReference"}, model)
    ref = _wav(tmp_path / "ref.wav")
    with patch.dict("sys.modules", _pocket_tts()):
        with pytest.raises(EOFError) as caught:
            ns["_run_create_voice"]("n", ref)
    assert not isinstance(caught.value, ns["UndecodableReference"]) and model.prompted == [ref]


def test_the_reader_classifies_libsndfile_and_value_errors_and_passes_everything_else_through():
    ns = _worker({"_read_reference", "UndecodableReference"})
    libsndfile_error = type("LibsndfileError", (RuntimeError,), {})
    for error in (libsndfile_error("Format not recognised"), ValueError("buffer size must be a multiple")):
        with patch.dict("sys.modules", _pocket_tts(audio_read=_raising(error))):
            with pytest.raises(ns["UndecodableReference"]):
                ns["_read_reference"]("ref.m4a")
    for error in (ImportError("soundfile is required"), RuntimeError("torch"), OSError("disk full")):
        with patch.dict("sys.modules", _pocket_tts(audio_read=_raising(error))):
            with pytest.raises(type(error)):  # the worker's install or host, not the client's file: a 500
                ns["_read_reference"]("ref.wav")


def test_the_coded_422_carries_the_stable_code_and_a_fixed_message():
    rejection = _worker({"_unsupported_audio"})["_unsupported_audio"]()
    assert rejection.status_code == 422 and rejection.detail["code"] == UNSUPPORTED_AUDIO_CODE
    assert rejection.detail["message"] == "Reference audio could not be decoded"


def test_both_reference_routes_answer_the_decode_failure_before_the_500_and_no_detail_carries_exception_text():
    """The routes are decorated with ``@app.post``, so they cannot be loaded alone: pin their branches by text."""
    text = _TEMPLATE.read_text(encoding="utf-8")
    for route, end in (("async def clone_voice", "async def list_voices"), ("async def create_voice", "@app.delete")):
        body = text.split(route, 1)[1].split(end, 1)[0]
        assert body.index("except UndecodableReference") < body.index("except Exception"), route
        assert "raise _unsupported_audio() from e" in body, route
    assert "{e}" not in "".join(line for line in text.splitlines() if "HTTPException(" in line)
    # The worker cannot import the backend, so it holds its own copy of the code: pin the two equal (#18477).
    assert f'\nUNSUPPORTED_AUDIO_CODE = "{UNSUPPORTED_AUDIO_CODE}"\n' in text
