# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /voice/transcribe`` for a voice turn: what the recogniser is told and what is answered (#20113).

Identification and recognition are stood in for, so this shows routing only, not that a language is heard.
"""

from unittest.mock import AsyncMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import voice
from security_layer import SecurityLayer
from voice_processing import by_choice, conversation_language
from voice_processing.providers import selection

_PLAIN = {"text": "said", "language": "unknown", "confidence": 0.9}


@pytest.fixture
def route(monkeypatch):
    """``post(form, heard)`` -> the answer, and the language the recogniser was told."""
    recognise = AsyncMock(return_value=dict(_PLAIN))
    monkeypatch.setattr(voice, "_transcribe_with_whisper", recognise)
    monkeypatch.setattr(selection, "recognition_choice", lambda: selection.LOCAL)
    monkeypatch.setattr(conversation_language, "configured_speech_language", lambda: None)
    monkeypatch.setattr(conversation_language, "_model_takes", lambda code: True)
    app = FastAPI()
    app.include_router(voice.router, prefix="/api/voice")
    app.state.security_layer = create_autospec(SecurityLayer, instance=True, spec_set=True)
    app.state.security_layer.check_permission.return_value = True
    client = TestClient(app)

    def post(form, heard, wav):
        identify = AsyncMock(return_value=heard)
        monkeypatch.setattr(conversation_language, "_identify", identify)
        response = client.post("/api/voice/transcribe", files={"audio": ("a.wav", wav, "audio/wav")}, data=form)
        assert response.status_code == 200, response.text
        return response.json(), recognise.await_args.args[2], identify

    post.client = client
    return post


@pytest.mark.parametrize("preference, spoken", [("lv", "en"), ("en", "lv")])
def test_the_language_spoken_beats_the_preference(route, fixture_wav, preference, spoken) -> None:
    form = {"voice_turn": "true", "language_hint": preference}

    body, told, _ = route(form, (spoken, 0.95, 3.0), fixture_wav)

    assert told == spoken
    assert body == {**_PLAIN, "turn_language": spoken, "turn_language_source": "spoken", "turn_language_heard": spoken}


def test_a_short_turn_keeps_the_last_turns_language(route, fixture_wav) -> None:
    form = {"voice_turn": "true", "language_hint": "en", "previous_language": "lv"}

    body, told, _ = route(form, ("en", 0.9, 0.4), fixture_wav)

    assert (told, body["turn_language"], body["turn_language_source"]) == ("lv", "lv", "carried")


def test_dictation_is_answered_as_before_and_nothing_is_identified(route, fixture_wav) -> None:
    body, told, identify = route({"language_hint": "lv"}, ("en", 0.95, 3.0), fixture_wav)

    assert (body, told) == (_PLAIN, "")
    identify.assert_not_awaited()


def test_a_named_language_is_not_identified(route, fixture_wav) -> None:
    body, told, identify = route({"voice_turn": "true", "language": "lv-LV"}, ("en", 0.95, 3.0), fixture_wav)

    assert (told, body["turn_language"], body["turn_language_source"]) == ("lv-LV", "lv", "named")
    identify.assert_not_awaited()


def test_a_provider_is_given_the_turn_and_never_a_carried_language_as_named(route, fixture_wav, monkeypatch) -> None:
    provider = AsyncMock(return_value=dict(_PLAIN))
    monkeypatch.setattr(by_choice, "clip_result", provider)
    identify = AsyncMock(return_value=("en", 0.9, 0.4))
    monkeypatch.setattr(conversation_language, "_identify", identify)
    form = {"voice_turn": "true", "language_hint": "lv"}

    response = route.client.post(
        "/api/voice/transcribe", files={"audio": ("a.wav", fixture_wav, "audio/wav")}, data=form
    )

    assert response.status_code == 200, response.text
    language, hint, turn = provider.await_args.args[1:]
    assert (language, hint, turn.code, turn.source) == ("", "lv", "lv", "preference")
