# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One English recording reaches ONE Whisper engine through both STT entry points (#18272, #17781 AC1).

The transcriber (``SpeechProviderRegistry`` -> ``WhisperProvider``) and ``POST /voice/transcribe`` each import
the loader their own way. The engine is planted where both must find it -- the loader's own cache,
``media.audio.pipeline._whisper_pipeline`` -- so neither entry point is patched. If either is pointed at
another engine, that engine never sees the file and this fails. Assertions are about which engine was reached,
never about the transcript text.
"""

import math
import struct
import wave
from pathlib import Path
from unittest.mock import create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice import router as voice_router
from media.audio import pipeline as audio_pipeline
from security_layer import SecurityLayer
from voice_processing.providers import SpeechProviderRegistry
from voice_processing.providers.whisper_provider import WhisperProvider


class _Asr:
    def __call__(self, inputs, *, return_timestamps=None, generate_kwargs=None):
        raise NotImplementedError


def _tone_wav(path) -> bytes:
    """A non-silent 1 s tone written to *path*, returned as bytes, so the silence-hallucination gates cannot drop the transcript."""
    rate = 16_000
    frames = b"".join(struct.pack("<h", int(12_000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(rate))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)
    return path.read_bytes()


@pytest.fixture
def seen() -> list[tuple[bytes, dict | None]]:
    """What the engine was handed, as ``(file content, generate_kwargs)`` per call."""
    return []


@pytest.fixture
def engine(monkeypatch, seen):
    asr = create_autospec(_Asr, instance=True, spec_set=True)
    result = {
        "text": "hello world",
        "language": "en",
        "chunks": [{"text": "hello world", "timestamp": (0.0, 1.0)}],
    }

    files: list[bytes] = []
    read = audio_pipeline.pcm_for_model

    def _read(path, **kw):
        # The route's temp file is removed afterwards: capture its content now.
        files.append(Path(path).read_bytes())
        return read(path, **kw)

    monkeypatch.setattr(audio_pipeline, "pcm_for_model", _read)

    def _record(inputs, *, return_timestamps=None, generate_kwargs=None):
        seen.append((files[-1], generate_kwargs))
        return result

    asr.side_effect = _record
    monkeypatch.setattr(audio_pipeline, "_TRANSFORMERS_AVAILABLE", True)
    monkeypatch.setattr(audio_pipeline, "_whisper_pipeline", asr)
    return asr


def _registry(monkeypatch) -> SpeechProviderRegistry:
    import voice_processing.providers as providers_pkg
    import voice_processing.providers.registry_init as registry_init
    from voice_processing.providers import selection

    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers_pkg, "_registry", fresh)
    monkeypatch.setattr(selection, "_PROVIDER_MAP", {})
    registry_init.initialize_providers()
    return fresh


def _route_client() -> TestClient:
    app = FastAPI()
    app.include_router(voice_router, prefix="/api/voice")
    security = create_autospec(SecurityLayer, instance=True, spec_set=True)
    security.check_permission.return_value = True
    app.state.security_layer = security
    return TestClient(app, raise_server_exceptions=True)


@pytest.mark.asyncio
async def test_the_transcriber_and_the_route_reach_the_same_engine_with_the_same_file(
    monkeypatch, tmp_path, engine, seen
):
    clip = tmp_path / "clip.wav"
    audio = _tone_wav(clip)

    outcome = await _registry(monkeypatch).transcribe_with_fallback(str(clip), "en")
    assert isinstance(outcome.provider, WhisperProvider)
    assert engine.call_count == 1

    response = _route_client().post(
        "/api/voice/transcribe", files={"audio": ("clip.wav", audio, "audio/wav")}, data={"language": "en"}
    )
    assert response.status_code == 200, response.text
    assert engine.call_count == 2, "the route did not reach the engine the transcriber used"
    assert [content for content, _ in seen] == [audio, audio], "an entry sent a different recording"
    assert [kwargs for _, kwargs in seen] == [{"language": "en"}] * 2, "an entry dropped the language hint"
