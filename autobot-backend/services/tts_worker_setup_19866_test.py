# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An installation without a speech worker says so and calls nothing; one with a loopback worker calls it (#19866)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.speech_output_health import probe_speech_output
from api.voice_failures import SPEECH_NOT_INSTALLED_CODE, speech_unavailable
from autobot_shared.ssot_config import VMConfig, config
from services.tts_client import TTSClient
from services.tts_worker_setup import TTSWorkerNotConfigured


@pytest.fixture
def no_worker(monkeypatch):
    """What docker/.env.docker gives an installation that names no worker."""
    monkeypatch.setattr(config.vm, "tts", "")


def test_a_blank_host_stays_blank(monkeypatch):
    monkeypatch.setenv("AUTOBOT_TTS_WORKER_HOST", "")

    assert VMConfig(_env_file=None).tts == ""


def test_an_unset_host_is_loopback(monkeypatch):
    monkeypatch.delenv("AUTOBOT_TTS_WORKER_HOST", raising=False)

    assert VMConfig(_env_file=None).tts == "127.0.0.1"


def test_without_a_worker_there_is_no_address(no_worker):
    assert config.tts_worker_url == ""


async def _streamed(client):
    return [chunk async for chunk in client.stream_or_synthesize("hi")]


_CALLS = {
    "synthesize": lambda client: client.synthesize("hi"),
    "stream": _streamed,
    "clone": lambda client: client.clone_voice("hi", b"RIFF"),
    "list": lambda client: client.list_voices(),
    "create": lambda client: client.create_voice("n", b"RIFF"),
    "delete": lambda client: client.delete_voice("v"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", _CALLS.values(), ids=_CALLS.keys())
async def test_without_a_worker_every_call_is_refused_and_nothing_is_requested(no_worker, call):
    http = MagicMock()
    with patch("services.tts_client.get_http_client", return_value=http):
        with pytest.raises(TTSWorkerNotConfigured):
            await call(TTSClient())

    http.tracked_request.assert_not_called()


@pytest.mark.asyncio
async def test_without_a_worker_the_client_is_not_available_and_requests_nothing(no_worker):
    http = MagicMock()
    with patch("services.tts_client.get_http_client", return_value=http):
        assert await TTSClient().is_available() is False

    http.tracked_request.assert_not_called()


@pytest.mark.asyncio
async def test_a_fleet_worker_on_loopback_is_still_called(monkeypatch):
    monkeypatch.setattr(config.vm, "tts", "127.0.0.1")
    response = MagicMock(status=200, read=AsyncMock(return_value=b"RIFF"))
    http = MagicMock()
    http.tracked_request.return_value.__aenter__ = AsyncMock(return_value=response)
    http.tracked_request.return_value.__aexit__ = AsyncMock(return_value=False)

    with patch("services.tts_client.get_http_client", return_value=http):
        assert await TTSClient().synthesize("hi") == b"RIFF"

    assert http.tracked_request.call_args.args[1] == f"{config.tts_worker_url}/tts/synthesize"


def test_the_routes_answer_not_installed_and_say_what_to_do():
    answer = speech_unavailable(TTSWorkerNotConfigured("none"))

    assert answer.status_code == 503
    assert answer.detail["code"] == SPEECH_NOT_INSTALLED_CODE
    assert "AUTOBOT_TTS_WORKER_HOST" in answer.detail["message"]


@pytest.mark.asyncio
async def test_the_health_entry_says_why(no_worker):
    entry = await probe_speech_output()

    assert entry.status == "not_applicable"
    assert "AUTOBOT_TTS_WORKER_HOST" in entry.detail
