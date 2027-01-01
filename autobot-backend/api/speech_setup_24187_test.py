# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24187: the speech setup routes save the one choice, admit the SLM by name and return no key."""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import speech_setup
from auth_service_opt_in import SERVICE_OPT_IN_ATTR
from voice_processing.providers import selection


def test_the_service_key_is_admitted_by_name_on_the_read_route_only():
    named = {route.name: getattr(route.endpoint, SERVICE_OPT_IN_ATTR, None) for route in speech_setup.router.routes}

    assert named == {
        "speech_setup_status": None,
        "read_speech_setup": "slm-voice-proxy",
        "choose_speech_recognition": None,
        "choose_speech_output": None,
        "read_speech_server": None,
        "save_speech_server": None,
        "read_speech_output_server": None,
        "save_speech_output_server": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [None, "local", "deepgram"])
async def test_the_choice_is_saved_and_answered_as_saved(monkeypatch, choice):
    saved = []
    monkeypatch.setattr(selection, "_store", saved.append)
    monkeypatch.setattr(selection, "recognition_choice", lambda: choice)
    monkeypatch.setattr(selection, "list_available_providers", lambda: [])
    monkeypatch.setattr(speech_setup, "audit_log_from_request", AsyncMock())

    answer = await speech_setup.choose_speech_recognition(speech_setup.SpeechChoice(choice=choice), MagicMock())

    assert saved == [{None: "unconfigured", "local": "none"}.get(choice, choice)]
    assert answer.choice == choice


@pytest.mark.asyncio
async def test_a_save_without_its_record_succeeds_and_is_audited(tmp_path, monkeypatch):
    await asyncio.to_thread((tmp_path / "a-file").write_text, "", encoding="utf-8")
    monkeypatch.setattr(selection, "_choice_path", lambda: tmp_path / "speech_recognition.json")
    monkeypatch.setattr(selection, "_record_path", lambda: tmp_path / "a-file" / "record")  # cannot be made
    monkeypatch.setattr(selection, "list_available_providers", lambda: [])
    audit = AsyncMock()
    monkeypatch.setattr(speech_setup, "audit_log_from_request", audit)

    answer = await speech_setup.choose_speech_recognition(speech_setup.SpeechChoice(choice="local"), MagicMock())

    assert answer.choice == "local"
    assert selection.recognition_choice() == "local"
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_key_state_is_read_off_the_event_loop(monkeypatch):
    seen: list[int] = []

    def listing() -> list:
        seen.append(threading.get_ident())
        return []

    monkeypatch.setattr(selection, "list_available_providers", listing)
    monkeypatch.setattr(selection, "recognition_choice", lambda: None)

    await speech_setup.read_speech_setup()

    assert seen and threading.get_ident() not in seen


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "unheard-of"])
async def test_a_name_that_is_no_providers_is_refused_and_nothing_is_saved(monkeypatch, name):
    saved = []
    monkeypatch.setattr(selection, "_store", saved.append)

    with pytest.raises(HTTPException) as refused:
        await speech_setup.choose_speech_recognition(speech_setup.SpeechChoice(choice=name), MagicMock())

    assert refused.value.status_code == 422
    assert saved == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "supported", "here", "missing"),
    [
        ("local", True, False, True),
        ("local", True, True, False),
        ("local", False, False, False),
        ("deepgram", True, False, False),
        (None, True, False, False),
    ],
)
async def test_the_status_says_when_the_chosen_local_model_is_not_downloaded(
    monkeypatch, choice, supported, here, missing
):
    monkeypatch.setattr(selection, "recognition_choice", lambda: choice)
    monkeypatch.setattr(speech_setup, "local_models_supported", lambda: supported)
    monkeypatch.setattr(speech_setup.model_gate, "default_model_here", lambda: here)

    answer = await speech_setup.speech_setup_status({})

    assert answer.local_model_missing is missing


def test_the_server_address_is_read_with_the_slm_permission_only():
    route = next(r for r in speech_setup.router.routes if r.name == "read_speech_server")

    assert [d.dependency.slm_action for d in route.dependencies] == ["speech-setup.server.read"]
    assert "server" not in speech_setup.SpeechSetup.model_fields


@pytest.mark.parametrize("body", [{}, {"base_url": ""}, {"base_url": "", "model_id": "", "url": "x"}])
def test_a_body_that_does_not_name_both_clears_nothing(body):
    with pytest.raises(ValueError):
        speech_setup.SpeechServerSettings(**body)


@pytest.mark.asyncio
async def test_a_public_http_address_is_not_saved(monkeypatch):
    saved = MagicMock()
    monkeypatch.setattr(speech_setup.speech_server, "save_server", saved)
    body = speech_setup.SpeechServerSettings(base_url="http://8.8.8.8:8000", model_id="m")

    with pytest.raises(HTTPException) as refused:
        await speech_setup.save_speech_server(body, MagicMock())

    assert (refused.value.status_code, refused.value.detail) == (422, "speech_server_needs_https")
    saved.assert_not_called()
