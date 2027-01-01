# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23066: the chosen speech provider is the one that speaks, nothing is chosen on a new install, and no other path
asks for the speech client. The speech service is stood in for."""

import ast
import asyncio
import io
import threading
import wave
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import speech_setup, voice_synthesis
from autobot_shared import ssot_config
from services import speech_output
from services.offline_speech import OfflineSpeechEngine, OfflineSpeechUnavailable
from services.tts_client import TTSWorkerUnavailable
from testkit.speech_routes import answers, post, speech
from voice_interface import VoiceInterface
from voice_processing.synthesis import selection

_BACKEND = Path(__file__).resolve().parents[2]
#: The real resolution, over the stand-in that ``speech`` puts in its place.
_RESOLVE = speech_output.resolve_tts_provider
#: Where the speech client may be asked for: its own module and the provider that wraps it.
_MAY_ASK = {"services/tts_client.py", "voice_processing/synthesis/local_worker.py"}
_ENGINE = "voice_processing.synthesis.offline.get_offline_speech_engine"


def _wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(22050)
        out.writeframes(bytes(200))
    return buffer.getvalue()


@pytest.fixture()
def choice_file(tmp_path, monkeypatch):
    """A new install: no saved choice and no default."""
    path = tmp_path / "speech_output.json"
    monkeypatch.setattr(selection, "_output_choice_path", lambda: path)
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "")
    return path


def test_a_new_install_is_not_configured(choice_file):
    assert selection.speech_output_choice() is None


def test_a_saved_choice_wins_over_the_default(choice_file, monkeypatch):
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "local")
    assert selection.speech_output_choice() == "local"

    selection.set_speech_output_choice(None)

    assert selection.speech_output_choice() is None


@pytest.mark.parametrize("content", ["{", "[]", '{"tts_provider": 1}', '{"tts_provider": "unheard-of"}'])
def test_a_file_that_names_no_provider_chooses_nothing(choice_file, monkeypatch, content):
    monkeypatch.setenv("AUTOBOT_SPEECH_OUTPUT_PROVIDER", "local")
    choice_file.write_text(content, encoding="utf-8")

    assert selection.speech_output_choice() is None


def test_an_unknown_name_is_not_saved(choice_file):
    with pytest.raises(ValueError):
        selection.set_speech_output_choice("unheard-of")

    assert not choice_file.exists()


@pytest.mark.asyncio
async def test_the_slm_page_route_saves_the_choice_and_answers_it(choice_file, monkeypatch):
    monkeypatch.setattr(speech_setup.selection, "recognition_choice", lambda: None)
    monkeypatch.setattr(speech_setup.selection, "list_available_providers", lambda: [])
    monkeypatch.setattr(speech_setup, "audit_log_from_request", AsyncMock())
    monkeypatch.setattr("voice_processing.speech_output_server.read_output_server", lambda: None)

    with patch(_ENGINE, return_value=MagicMock(available=False)):
        answer = await speech_setup.choose_speech_output(speech_setup.SpeechChoice(choice="local"), MagicMock())

    assert answer.output_choice == "local"
    assert [(p.id, p.external, p.languages, p.installed) for p in answer.output_providers] == [
        ("local", False, ["en"], True),
        ("offline", False, ["en"], False),
        ("openai_compatible", True, [], True),
    ]


@pytest.mark.parametrize(
    ("written", "host", "chosen"),
    [
        (None, "10.0.0.9", "local"),  # an environment written before the variable, with a worker named
        (None, None, None),
        ("", "127.0.0.1", None),  # the deployment says there is no worker; the address always has a default
        ("local", None, "local"),
    ],
)
def test_what_is_chosen_before_anything_is_saved(choice_file, monkeypatch, written, host, chosen):
    for name, value in (("AUTOBOT_SPEECH_OUTPUT_PROVIDER", written), ("AUTOBOT_TTS_WORKER_HOST", host)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(ssot_config.config, "vm", ssot_config.VMConfig(_env_file=None))

    assert selection.speech_output_choice() == chosen


@pytest.fixture()
def offline_chosen(choice_file):
    """An administrator chose the offline engine; the engine itself is stood in for."""
    selection.set_speech_output_choice("offline")
    with patch(_ENGINE) as engine:
        engine.return_value.synthesize_wav = AsyncMock(return_value=_wav())
        engine.return_value.speak = AsyncMock()
        yield engine.return_value


@pytest.mark.parametrize("stream", ["false", "true"])
def test_the_chosen_offline_engine_speaks_and_the_worker_is_not_asked(offline_chosen, fixture_wav, stream):
    with speech(fixture_wav) as (client, tts, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        response = client.post("/api/voice/synthesize", data={"text": "hello", "stream": stream})

    assert response.status_code == 200, response.text
    offline_chosen.synthesize_wav.assert_called_once_with("hello", 150)
    tts.synthesize.assert_not_awaited()
    tts.stream_or_synthesize.assert_not_called()


def test_an_offline_engine_that_is_not_there_is_a_coded_503(offline_chosen, fixture_wav):
    offline_chosen.synthesize_wav.side_effect = OfflineSpeechUnavailable("not installed")
    with speech(fixture_wav) as (client, _, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        response = post(client, fixture_wav, "synthesize", "hello")

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "voice.speech_unavailable"


def test_cloning_with_the_offline_engine_is_refused_with_a_code(offline_chosen, fixture_wav):
    with speech(fixture_wav) as (client, _, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        response = post(client, fixture_wav, "clone-voice", "hello")

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "voice.provider_cannot"


@pytest.mark.asyncio
async def test_deleting_a_voice_of_the_offline_engine_is_refused_with_a_code(offline_chosen):
    with pytest.raises(HTTPException) as refused:
        await voice_synthesis.voice_delete_api("default")

    assert refused.value.status_code == 422
    assert refused.value.detail["code"] == "voice.provider_cannot"


@pytest.mark.asyncio
async def test_server_playback_with_the_offline_engine_uses_the_configured_rate(offline_chosen, tmp_path):
    config = tmp_path / "config.yaml"
    settings = "voice_interface:\n  pyttsx3_rate: 120\n  pyttsx3_volume: 0.5\n"
    await asyncio.to_thread(config.write_text, settings, encoding="utf-8")

    interface = await asyncio.to_thread(VoiceInterface, str(config))
    result = await interface.speak_text("hello")

    assert result["status"] == "success"
    offline_chosen.speak.assert_called_once_with("hello", 120, 0.5)


def _sources():
    for path in _BACKEND.rglob("*.py"):
        name = path.relative_to(_BACKEND).as_posix()
        if not ({"tests", "testkit", "venv", "node_modules"} & set(name.split("/"))) and "_test" not in path.stem:
            if not path.name.startswith("test_"):
                yield name, path.read_text(encoding="utf-8", errors="replace")


def test_no_synthesis_path_outside_the_provider_asks_for_the_speech_client():
    asking = set()
    for name, text in _sources():
        if "get_tts_client" not in text and "TTSClient" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call):
                called = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if called in {"get_tts_client", "TTSClient"}:
                    asking.add(name)
            if isinstance(node, ast.ImportFrom) and any(a.name == "get_tts_client" for a in node.names):
                asking.add(name)

    assert asking == _MAY_ASK


@pytest.mark.parametrize("route", ["synthesize", "speak", "clone-voice"])
def test_every_route_says_that_nothing_is_configured(choice_file, fixture_wav, route):
    with speech(fixture_wav) as (client, tts, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        response = post(client, fixture_wav, route, "hello")

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "voice.speech_not_configured"
    tts.synthesize.assert_not_awaited()


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_the_connection_says_so_and_ends_the_sentence(choice_file, fixture_wav, kind):
    with speech(fixture_wav) as (client, tts, _), patch.object(speech_output, "resolve_tts_provider", _RESOLVE):
        with client.websocket_connect("/api/voice/stream") as socket:
            seen = answers(socket, kind, "hello")

    assert [message["type"] for message in seen] == ["error", "tts_end"]
    assert seen[0]["code"] == "voice.speech_not_configured"
    tts.stream_or_synthesize.assert_not_called()


@pytest.mark.parametrize("stream", ["false", "true"])
def test_a_failing_chosen_provider_is_replaced_by_none(fixture_wav, stream):
    with speech(fixture_wav) as (client, tts, _):
        tts.synthesize.side_effect = TTSWorkerUnavailable("503")
        tts.stream_or_synthesize.side_effect = TTSWorkerUnavailable("503")
        response = client.post("/api/voice/synthesize", data={"text": "hello", "stream": stream})

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "voice.speech_unavailable"


@pytest.mark.parametrize("kind", ["speak", "speak_sentence"])
def test_a_chosen_provider_that_is_not_there_ends_the_sentence(fixture_wav, kind):
    gone = TTSWorkerUnavailable("not registered")
    with speech(fixture_wav) as (client, _, _), patch.object(speech_output, "resolve_tts_provider", side_effect=gone):
        with client.websocket_connect("/api/voice/stream") as socket:
            seen = answers(socket, kind, "hello")

    assert [message["type"] for message in seen] == ["error", "tts_end"]
    assert seen[0]["code"] == "voice.speech_unavailable"


def test_a_choice_cleared_between_the_two_checks_ends_the_sentence(fixture_wav):
    cleared = speech_output.SpeechOutputNotConfigured("cleared")
    with speech(fixture_wav) as (client, tts, _):
        with patch.object(speech_output, "resolve_tts_provider", side_effect=[tts, cleared]):
            with client.websocket_connect("/api/voice/stream") as socket:
                socket.send_json({"type": "speak", "text": "hi", "sentence_id": "s1", "turn_language": "en"})
                seen = [socket.receive_json()]
                while seen[-1]["type"] != "tts_end":
                    seen.append(socket.receive_json())

    assert [m.get("code") for m in seen if m["type"] == "error"] == ["voice.speech_not_configured"]


async def _until(condition) -> None:
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen in time")


@pytest.mark.asyncio
async def test_a_waiter_for_the_offline_engine_takes_no_thread_and_gives_its_place_up():
    engine, release, calls = OfflineSpeechEngine(), threading.Event(), []

    def _hold(text, rate, volume):
        calls.append(text)
        release.wait(5)

    with patch.object(engine, "_say", _hold):
        first = asyncio.create_task(engine.speak("first"))
        await _until(lambda: calls)
        second = asyncio.create_task(engine.speak("second"))
        await asyncio.sleep(0.1)
        second.cancel()
        third = asyncio.create_task(engine.speak("third"))
        release.set()
        await asyncio.wait_for(asyncio.gather(first, third), 5)

    assert calls == ["first", "third"]


@pytest.mark.asyncio
async def test_a_hung_synthesis_is_given_up_on_and_keeps_the_engine(monkeypatch):
    monkeypatch.setenv("AUTOBOT_OFFLINE_SPEECH_WAIT_SECONDS", "0.2")
    engine, release = OfflineSpeechEngine(), threading.Event()

    with patch.object(engine, "_render", lambda *_: release.wait(5) and b""):
        with pytest.raises(OfflineSpeechUnavailable, match="finish"):
            await engine.synthesize_wav("hi")
        with pytest.raises(OfflineSpeechUnavailable, match="busy"):
            await engine.synthesize_wav("hi")
    release.set()
