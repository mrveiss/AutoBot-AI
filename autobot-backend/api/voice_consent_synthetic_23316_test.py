# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A cloned voice needs the speaker's consent on record, and every synthesis route marks its audio synthetic (#23316).

The routes run as written; only the TTS provider is faked. The worker side runs out of ``tts-worker.py.j2`` via
``testkit.tts_worker_template``.
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
import logging
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient

from api.voice_consent import VOICE_CONSENT_REQUIRED_CODE
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.testfile_names import is_test_filename
from services.synthetic_audio import SYNTHETIC_AUDIO_HEADER, SYNTHETIC_AUDIO_VALUE
from testkit.tts_worker_template import load_tts_worker_template

_USER = {"user_id": "u-7", "role": "admin"}
_API = Path(__file__).resolve().parent
_SYNTHESIS_CALLS = {"synthesize", "stream_or_synthesize", "clone_voice", "synthesize_stream"}

#: The one module that calls a synthesis method (#24405), and its functions that do. Each marks inside the WAV.
_ENTRY = _API.parent / "services" / "speech_output.py"
SYNTHESIS_SITES = {"whole_wav", "wav_chunks", "cloned_wav"}
#: Every function under ``api/`` that takes audio from that module, and the function that marks what is sent.
#: ``_framed_audio_chunks`` is only ever the body of ``_synthesized_audio_response``'s streamed response.
AUDIO_CONSUMERS = {
    ("voice.py", "voice_clone_api"): "voice_clone_api",
    ("voice_synthesis.py", "_framed_audio_chunks"): "_synthesized_audio_response",
    ("voice_synthesis.py", "_synthesized_audio_response"): "_synthesized_audio_response",
    ("voice_stream.py", "_stream_chunks_pipelined"): "_stream_chunks_pipelined",
}


def _wav() -> bytes:
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 160)
    return buf.getvalue()


def _upload() -> UploadFile:
    return UploadFile(file=io.BytesIO(_wav()), filename="ref.wav")


def _request():
    layer = types.SimpleNamespace(check_permission=lambda role, perm: True, audit_log=lambda *a: None)
    app = types.SimpleNamespace(state=types.SimpleNamespace(security_layer=layer))
    return types.SimpleNamespace(app=app, is_disconnected=AsyncMock(return_value=False))


# ---------------------------------------------------------------- consent (AC1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "speaker", ["", "   ", "\u200b\u2060", " \u200c "], ids=["empty", "blank", "zero-width", "joiner-only"]
)
async def test_creating_a_clone_without_an_attestation_is_refused_with_400(speaker):
    from api.voice_synthesis import voice_create_api

    tts = types.SimpleNamespace(create_voice=AsyncMock())
    decode = AsyncMock()
    with (
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("media.audio.reference_wav.to_reference_wav", decode),
        pytest.raises(HTTPException) as caught,
    ):
        await voice_create_api(
            name="n", audio=_upload(), current_user=_USER, consent_self=False, consent_speaker=speaker
        )
    assert caught.value.status_code == 400 and caught.value.detail["code"] == VOICE_CONSENT_REQUIRED_CODE
    decode.assert_not_called()  # the consent is checked before the reference is decoded
    tts.create_voice.assert_not_called()


@pytest.mark.asyncio
async def test_a_one_off_clone_without_an_attestation_is_refused_with_400():
    from api.voice import voice_clone_api

    tts = types.SimpleNamespace(clone_voice=AsyncMock())
    with patch("services.speech_output.resolve_tts_provider", return_value=tts), pytest.raises(HTTPException) as caught:
        await voice_clone_api(
            _request(), text="t", reference_audio=_upload(), current_user=_USER, consent_self=False, consent_speaker=""
        )
    assert caught.value.status_code == 400 and caught.value.detail["code"] == VOICE_CONSENT_REQUIRED_CODE
    tts.clone_voice.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("consent_self", "speaker", "expected"),
    [
        (True, "", {"self_clone": True, "speaker": None}),
        (False, " Anna  Bērziņa ", {"self_clone": False, "speaker": "Anna Bērziņa"}),
        # ZWNJ joins letters in a Persian name: it is discounted for emptiness, never stripped from the name
        (False, "مهر\u200cناز", {"self_clone": False, "speaker": "مهر\u200cناز"}),
    ],
    ids=["self", "named-speaker", "persian-zwnj"],
)
async def test_an_attested_clone_reaches_the_worker_with_its_consent_record(consent_self, speaker, expected):
    from api.voice_synthesis import voice_create_api

    tts = types.SimpleNamespace(create_voice=AsyncMock(return_value={"id": "v1", "name": "n"}))
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        await voice_create_api(
            name="n", audio=_upload(), current_user=_USER, consent_self=consent_self, consent_speaker=speaker
        )
    consent = tts.create_voice.await_args.kwargs["consent"]
    assert {k: consent[k] for k in expected} == expected
    assert consent["attested_by"] == "u-7" and consent["attested_at"]  # from the session and the clock, not the form


def _worker(tmp_path, voices: dict, provide: dict | None = None) -> dict:
    (tmp_path / "metadata.json").write_text(json.dumps({"voices": voices}), encoding="utf-8")
    return load_tts_worker_template(
        {"list_voices", "create_voice"},
        provide={
            "app": types.SimpleNamespace(get=lambda *_a, **_k: (lambda h: h), post=lambda *_a, **_k: (lambda h: h)),
            "VOICES_DIR": tmp_path,
            "BUILTIN_VOICES": [],
            "_model_loaded": True,
            "logger": logging.getLogger("tts-worker-test"),
            **(provide or {}),
        },
    )


def test_a_voice_that_predates_the_record_is_listed_as_consent_not_recorded_not_deleted(tmp_path):
    record = {"self_clone": True, "speaker": None, "attested_by": "u-7", "attested_at": "2026-12-19T00:00:00+00:00"}
    ns = _worker(tmp_path, {"old": {"name": "Old"}, "new": {"name": "New", "consent": record}})
    listed = {v["id"]: v for v in json.loads(asyncio.run(ns["list_voices"]()).body)}
    assert listed["old"]["consent"] is None  # shown as "consent not recorded"; the voice is still there
    assert listed["new"]["consent"] == record


def test_the_worker_stores_the_record_it_is_sent_and_refuses_a_malformed_one(tmp_path):
    stored = []

    def _run_create_voice(name, path, consent=None):
        stored.append(consent)
        return "v1"

    ns = _worker(tmp_path, {}, {"_run_create_voice": _run_create_voice})
    record = {"self_clone": True, "speaker": None, "attested_by": "u-7", "attested_at": "now"}
    asyncio.run(ns["create_voice"](name="n", audio=_upload(), consent=json.dumps(record)))
    assert stored == [record]
    with pytest.raises(HTTPException) as caught:
        asyncio.run(ns["create_voice"](name="n", audio=_upload(), consent="[1]"))
    assert caught.value.status_code == 400


# ---------------------------------------------------------------- synthetic marker (AC2)


def _functions(path: Path) -> list:
    nodes = ast.walk(ast.parse(path.read_text(encoding="utf-8")))
    return [n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _called(fn: ast.AST) -> set[str]:
    """The names *fn* calls, as a plain name or as an attribute."""
    calls = (n.func for n in ast.walk(fn) if isinstance(n, ast.Call))
    return {f.id if isinstance(f, ast.Name) else getattr(f, "attr", "") for f in calls}


def _callers(names: set[str]) -> set[tuple[str, str]]:
    """The functions under ``api/`` that call one of *names*."""
    return {
        (path.name, fn.name)
        for path in sorted(_API.glob("*.py"))
        if not is_test_filename(path.name)
        for fn in _functions(path)
        if _called(fn) & names
    }


def test_every_synthesis_route_is_enumerated_and_marks_through_the_one_helper():
    assert _callers(_SYNTHESIS_CALLS) == set()  # no route calls a speech service past the one entry
    entry = {fn.name: fn for fn in _functions(_ENTRY) if _called(fn) & _SYNTHESIS_CALLS}
    assert set(entry) == SYNTHESIS_SITES  # a new synthesis call site must be added here, and marked
    for name, fn in entry.items():
        assert "mark_wav_synthetic" in _called(fn), f"{name} does not mark its audio"
    assert _callers(SYNTHESIS_SITES) == set(AUDIO_CONSUMERS)
    for (module, _site), marker in AUDIO_CONSUMERS.items():
        fn = next(n for n in _functions(_API / module) if n.name == marker)
        assert "mark_synthetic" in _called(fn), f"{module}:{marker} does not mark its audio"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
async def test_speak_and_synthesize_mark_their_audio(stream):
    from api.voice_synthesis import _synthesized_audio_response

    async def _stream(*_args, **_kwargs):
        yield _wav()

    tts = types.SimpleNamespace(synthesize=AsyncMock(return_value=_wav()), stream_or_synthesize=_stream)
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        # An explicit voice: no profile lookup.
        response = await _synthesized_audio_response(_request(), "hi", "alba", "", stream)
    assert response.headers[SYNTHETIC_AUDIO_HEADER] == SYNTHETIC_AUDIO_VALUE


@pytest.mark.asyncio
async def test_a_one_off_clone_marks_its_audio():
    from api.voice import voice_clone_api

    tts = types.SimpleNamespace(clone_voice=AsyncMock(return_value=_wav()))
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        response = await voice_clone_api(
            _request(), text="t", reference_audio=_upload(), current_user=_USER, consent_self=True, consent_speaker=""
        )
    assert response.headers[SYNTHETIC_AUDIO_HEADER] == SYNTHETIC_AUDIO_VALUE


@pytest.mark.asyncio
async def test_the_voice_websocket_marks_its_speech_at_tts_start():
    from api.voice_stream import _stream_chunks_pipelined

    sent: list[dict] = []
    ws = types.SimpleNamespace(client_state=None, send_json=AsyncMock(side_effect=sent.append))

    async def _chunks(*_a, **_k):
        yield b"wav"

    tts = types.SimpleNamespace(stream_or_synthesize=_chunks)
    with (
        patch("services.speech_output.resolve_tts_provider", return_value=tts),
        patch("api.voice_stream._send_json", AsyncMock(side_effect=lambda _ws, msg: sent.append(msg) or True)),
    ):
        await _stream_chunks_pipelined(ws, "hello", asyncio.Event())
    start = next(m for m in sent if m["type"] == "tts_start")
    assert start[SYNTHETIC_AUDIO_HEADER] == SYNTHETIC_AUDIO_VALUE


def test_the_screens_form_reaches_the_worker_call_and_returns_audio():
    """The "try this voice" request reaches ``POST /voice/clone-voice`` in the form the screen sends it (#23397)."""
    from api.voice import router

    app = FastAPI()
    app.include_router(router, prefix="/api/voice")
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-7", "role": "admin"}
    app.state.security_layer = MagicMock()
    tts = MagicMock(clone_voice=AsyncMock(return_value=b"RIFF....WAVE"))
    converted = patch("media.audio.reference_wav.to_reference_wav", AsyncMock(return_value=b"wav"))

    with patch("services.speech_output.resolve_tts_provider", return_value=tts), converted:
        response = TestClient(app).post(
            "/api/voice/clone-voice",
            data={"text": "Hello there", "consent_self": "false", "consent_speaker": "Ada Lovelace"},
            files={"reference_audio": ("sample.wav", b"RIFF", "audio/wav")},
        )

    assert response.status_code == 200 and response.headers["content-type"] == "audio/wav"
    tts.clone_voice.assert_awaited_once_with("Hello there", b"wav")
