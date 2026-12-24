# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cloud speech credentials: vault-only, validated for Google, resolved off the event loop (#23409)."""

from __future__ import annotations

import json
import logging
import threading
from unittest.mock import AsyncMock, patch

import pytest

import voice_processing.providers.cloud.google_provider as gmod
from autobot_shared.logging_once import reset_log_once
from voice_processing.providers import ProviderFailed, ProviderUnavailable, selection
from voice_processing.providers.cloud.assemblyai_provider import AssemblyAIProvider
from voice_processing.providers.cloud.deepgram_provider import DeepgramProvider
from voice_processing.providers.cloud.google_provider import GoogleSpeechProvider

_NAME = "GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON"
_SA_JSON = '{"type": "service_account", "project_id": "p"}'  # pragma: allowlist secret
_PATH = "/etc/secret-marker-path/key.json"  # a key-file path, as existing deployments set the SDK variable
_BAD_JSON = '{"type": "service_account", secret-marker-bad'


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    return str(path)


@pytest.fixture
def google_lib(monkeypatch):
    monkeypatch.setattr(gmod, "_google_available", True)


@pytest.mark.parametrize("value", [_PATH, _BAD_JSON, "[]", '{"type": "authorized_user"}'])
@pytest.mark.asyncio
async def test_a_value_that_is_not_a_service_account_object_is_unconfigured(
    value, speech_vault, google_lib, audio, caplog
):
    speech_vault(_NAME, value)
    provider = GoogleSpeechProvider()
    with caplog.at_level(logging.DEBUG):
        assert provider.is_configured is False
        assert provider.is_available() is False  # polled again: still unconfigured, logged once
        with pytest.raises(ProviderUnavailable) as caught:
            await provider.transcribe(audio, "en")
    text = caplog.text + str(caught.value)
    assert "secret-marker" not in text and value not in text
    assert text.count("is not a service-account JSON object") <= 1


def test_the_google_provider_is_configured_for_a_service_account_object(speech_vault, google_lib):
    speech_vault(_NAME, _SA_JSON)
    assert GoogleSpeechProvider().is_configured is True


@pytest.mark.asyncio
async def test_a_rejected_credential_is_a_provider_failure_that_never_quotes_the_value(
    speech_vault, google_lib, audio, caplog, monkeypatch
):
    monkeypatch.setattr(selection, "_stored", lambda: "google")
    monkeypatch.setattr(gmod, "assert_egress_policy", AsyncMock())
    speech_vault(_NAME, _SA_JSON)
    with (
        patch.object(gmod, "_google_speech"),
        patch(
            "google.oauth2.service_account.Credentials.from_service_account_info",
            side_effect=ValueError("secret-marker-in-library-message"),
        ),
        caplog.at_level(logging.DEBUG),
        pytest.raises(ProviderFailed) as caught,
    ):
        await GoogleSpeechProvider().transcribe(audio, "en")
    assert "service-account credential rejected (ValueError)" in str(caught.value)
    assert "secret-marker" not in str(caught.value) and "secret-marker" not in caplog.text


def test_google_reads_the_vault_once_per_client_build(speech_vault, google_lib):
    speech_vault(_NAME, _SA_JSON)
    with (
        patch.object(gmod, "_google_speech") as speech,
        patch("google.oauth2.service_account.Credentials.from_service_account_info", return_value="c") as from_info,
    ):
        GoogleSpeechProvider._build_client(_SA_JSON)
    from_info.assert_called_once_with(json.loads(_SA_JSON))
    speech.SpeechClient.assert_called_once_with(credentials="c")


def test_the_environment_never_serves_the_google_path_or_json(speech_vault, google_lib, monkeypatch):
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", _PATH)
    monkeypatch.setenv(_NAME, _SA_JSON)
    assert GoogleSpeechProvider().is_configured is False


@pytest.mark.parametrize(
    "provider_cls, name",
    [(DeepgramProvider, "DEEPGRAM_API_KEY"), (AssemblyAIProvider, "ASSEMBLYAI_API_KEY"), (GoogleSpeechProvider, _NAME)],
)
@pytest.mark.asyncio
async def test_transcribe_resolves_the_key_off_the_event_loop(provider_cls, name, google_lib, audio):
    loop_thread = threading.get_ident()
    seen: list[int] = []

    def resolve(env_var: str, fallback: str = "") -> str:
        seen.append(threading.get_ident())
        return ""

    provider = provider_cls()
    with patch("services.provider_key_vault.resolve_provider_key", resolve), pytest.raises(ProviderUnavailable):
        await provider.transcribe(audio, "en")
    assert seen and loop_thread not in seen


def test_an_unreadable_vault_key_is_logged_once_not_on_every_poll(caplog):
    import voice_processing.providers.cloud.base as cloud_base
    from services.provider_key_vault import VaultKeyUnavailableError

    reset_log_once(cloud_base.logger)  # process-global dedupe: an earlier test must not have used up the one log
    provider = DeepgramProvider()
    with (
        patch("services.provider_key_vault.resolve_provider_key", side_effect=VaultKeyUnavailableError("N")),
        caplog.at_level(logging.ERROR),
    ):
        assert [provider.is_available() for _ in range(3)] == [False] * 3
    # One record, counted as records: its message names "unavailable" twice (outer text + the error).
    logged = [r for r in caplog.records if r.levelno >= logging.ERROR and "unavailable" in r.getMessage()]
    assert len(logged) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", ["list_providers", "set_provider"])
async def test_the_provider_routes_read_configured_state_off_the_event_loop(handler):
    import transcriber.routes.providers as routes

    loop_thread = threading.get_ident()
    seen: list[int] = []

    def listing() -> list:
        seen.append(threading.get_ident())
        return []

    with patch.object(routes, "list_available_providers", listing), patch.object(routes, "set_active_asr_provider"):
        if handler == "list_providers":
            await routes.list_providers()
        else:
            await routes.set_provider(routes.SetProviderRequest(provider=None))
    assert seen and loop_thread not in seen


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", ["list_providers", "set_provider"])
async def test_the_realtime_provider_routes_read_configured_state_off_the_event_loop(handler):
    import api.realtime_session as routes

    loop_thread = threading.get_ident()
    seen: list[int] = []

    def listing() -> list:
        seen.append(threading.get_ident())
        return []

    with patch.object(routes, "list_realtime_providers", listing), patch.object(routes, "set_active_provider"):
        if handler == "list_providers":
            await routes.list_providers()
        else:
            await routes.set_provider(routes.SetRealtimeProviderRequest(provider=None))
    assert seen and loop_thread not in seen
