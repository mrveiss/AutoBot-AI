# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Characterization of the one Whisper inference path (#17778, residuals of #17780).

Pins what ``/voice/transcribe`` -> ``media.audio.pipeline.transcribe_bytes`` hands
the ASR pipeline TODAY: the temp-file suffix per MIME type, ``generate_kwargs``,
``return_timestamps``, and the response shape. Later consolidation slices must
keep these passing; a change that alters what Whisper is fed has to say so here.

The fake pipeline is ``create_autospec`` of a class with the call signature the
code uses, so renaming or dropping a keyword reddens the test (the #17778
mock-discipline requirement) instead of being absorbed by a bare MagicMock.
"""

import os
from unittest.mock import create_autospec

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router as voice_router
from media.audio import pipeline as audio_pipeline
from media.audio.pipeline import WHISPER_MIME_SUFFIXES, transcribe_bytes
from security_layer import SecurityLayer

#: Union of the two pre-#17780 maps. Spelled out here, not derived from the
#: production dict, so dropping an entry there fails instead of falling back to .wav.
EXPECTED_SUFFIXES = {
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/webm": ".webm",
}


class _AsrPipeline:
    """The call shape ``transcribe_bytes`` uses on a transformers ASR pipeline."""

    def __call__(self, inputs, *, return_timestamps=None, generate_kwargs=None):
        raise NotImplementedError


class RecordingAsr:
    """Autospec'd ASR pipeline that records the file it was handed."""

    def __init__(self, output=None):
        self.seen: list[dict] = []
        self.mock = create_autospec(_AsrPipeline, instance=True, spec_set=True)
        self.mock.side_effect = self._call
        self._output = {"text": " hello world "} if output is None else output

    def read(self, path: str, **_kw):
        """Stands in for ``pcm_for_model``: records the file the samples would be read from."""
        with open(path, "rb") as fh:
            self.seen.append({"path": path, "suffix": os.path.splitext(path)[1], "payload": fh.read()})
        return np.zeros(1600, dtype=np.float32)

    def _call(self, inputs, *, return_timestamps=None, generate_kwargs=None):
        assert sorted(inputs) == ["raw", "sampling_rate"], "the model is handed samples, never a path"
        self.seen[-1].update(return_timestamps=return_timestamps, generate_kwargs=generate_kwargs)
        return self._output


def test_the_mime_map_is_exactly_the_union_of_the_two_old_maps() -> None:
    assert WHISPER_MIME_SUFFIXES == EXPECTED_SUFFIXES


_CONTENT = {
    ".wav": b"RIFF\x00\x00\x00\x00WAVE",
    ".mp3": b"\xff\xfb\x90\x00" + bytes(16),
    ".ogg": b"OggS" + bytes(12),
    ".m4a": b"\x00\x00\x00\x20ftypisom",
    ".flac": b"fLaC" + bytes(12),
    ".webm": b"\x1a\x45\xdf\xa3" + bytes(12),
}


@pytest.fixture
def recording_asr(monkeypatch) -> RecordingAsr:
    asr = RecordingAsr()
    monkeypatch.setattr(audio_pipeline, "pcm_for_model", asr.read)
    return asr


@pytest.mark.parametrize(("suffix", "content"), sorted(_CONTENT.items()))
def test_temp_file_suffix_follows_the_content_not_the_mime(recording_asr, suffix: str, content: bytes) -> None:
    transcribe_bytes(recording_asr.mock, content, mime="audio/unknown")
    assert recording_asr.seen[0]["suffix"] == suffix


def test_the_decoder_is_handed_the_bytes_and_the_file_is_removed_after(recording_asr) -> None:
    transcribe_bytes(recording_asr.mock, _CONTENT[".ogg"], mime="audio/ogg")
    assert recording_asr.seen[0]["payload"] == _CONTENT[".ogg"]
    assert not os.path.exists(recording_asr.seen[0]["path"])


def test_a_language_hint_is_forwarded_as_generate_kwargs(recording_asr) -> None:
    asr = recording_asr
    transcribe_bytes(asr.mock, _CONTENT[".wav"], mime="audio/wav", language="en")
    assert asr.seen[0]["generate_kwargs"] == {"language": "en"}


def test_no_language_hint_sends_empty_generate_kwargs(recording_asr) -> None:
    """Empty, never ``None``: the ASR pipeline ``update``s a dict with it (#23518)."""
    asr = recording_asr
    transcribe_bytes(asr.mock, _CONTENT[".wav"], mime="audio/wav", language="")
    assert asr.seen[0]["generate_kwargs"] == {}


def test_timestamps_are_never_requested(recording_asr) -> None:
    asr = recording_asr
    transcribe_bytes(asr.mock, _CONTENT[".wav"], mime="audio/wav")
    assert asr.seen[0]["return_timestamps"] is False


def test_the_output_is_stripped_and_defaults_are_unknown_language(recording_asr) -> None:
    result = transcribe_bytes(recording_asr.mock, _CONTENT[".wav"], mime="audio/wav")
    assert (result.text, result.language, result.chunks) == ("hello world", "unknown", [])


# ---- the /voice/transcribe response shape ---------------------------------


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    security = create_autospec(SecurityLayer, instance=True, spec_set=True)
    security.check_permission.return_value = True
    app.state.security_layer = security
    return TestClient(app, raise_server_exceptions=True)


def _plant(monkeypatch, asr: RecordingAsr) -> None:
    """Make *asr* the loaded model, and its ``read`` what turns the upload into samples."""
    monkeypatch.setattr(audio_pipeline, "get_whisper_pipeline", lambda: asr.mock)
    monkeypatch.setattr(audio_pipeline, "pcm_for_model", asr.read)


def _post(client: TestClient, content_type: str = "audio/wav", language: str = "", suffix: str = ".wav"):
    return client.post(
        "/api/voice/transcribe",
        files={"audio": ("clip", _CONTENT[suffix], content_type)},
        data={"language": language},
    )


def test_the_route_response_shape_for_recognised_speech(monkeypatch) -> None:
    asr = RecordingAsr({"text": "hello world", "language": "en"})
    _plant(monkeypatch, asr)
    body = _post(_client(), language="en").json()
    assert body == {"text": "hello world", "language": "en", "confidence": 0.9}
    assert asr.seen[0]["generate_kwargs"] == {"language": "en"}


def test_the_route_confidence_floor_for_empty_text_is_zero(monkeypatch) -> None:
    asr = RecordingAsr({"text": "   "})
    _plant(monkeypatch, asr)
    assert _post(_client()).json() == {"text": "", "language": "unknown", "confidence": 0.0}


def test_the_route_without_a_loaded_model_is_a_503_with_the_reason(monkeypatch) -> None:
    monkeypatch.setattr(audio_pipeline, "get_whisper_pipeline", lambda: None)
    response = _post(_client())
    assert response.status_code == 503
    assert "could not be loaded" in response.json()["detail"]


def test_the_route_takes_a_mime_type_with_parameters(monkeypatch) -> None:
    asr = RecordingAsr()
    _plant(monkeypatch, asr)
    _post(_client(), content_type="audio/webm;codecs=opus", suffix=".webm")
    assert asr.seen[0]["suffix"] == ".webm"


def test_an_inference_failure_is_a_500_with_the_reason_not_an_empty_200(monkeypatch) -> None:
    asr = RecordingAsr()
    asr.mock.side_effect = RuntimeError("model fell over")
    _plant(monkeypatch, asr)
    response = _post(_client())
    assert response.status_code == 500
    assert response.json()["detail"] == "Speech transcription failed"
    assert asr.mock.called, "the failure must be the model's, not one before it"
