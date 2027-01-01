# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The speaking rate (#23136): one range, what each provider is asked for, and a worker too old to apply it."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs

import pytest
import yaml

from autobot_shared.env_registry_voice import SPEAKING_RATE_RANGE
from autobot_shared.paths import project_root
from services import tts_rate
from services.offline_speech import DEFAULT_RATE
from services.tts_client import TTSClient
from testkit.tts_worker_template import load_tts_stretch, load_tts_worker_template
from voice_processing.synthesis.offline import OfflineSpeechSynthesis


def _http(headers: dict) -> MagicMock:
    frame = b"wav"
    resp = MagicMock(status=200, headers=headers)
    resp.read = AsyncMock(return_value=frame)
    resp.content.readexactly = AsyncMock(side_effect=[len(frame).to_bytes(4, "big"), frame, b"\0\0\0\0"])
    sent: list = []

    @asynccontextmanager
    async def tracked(method, url, **kwargs):
        sent.append(parse_qs(kwargs["data"]().decode()))
        yield resp

    client = MagicMock(sent=sent)
    client.tracked_request = tracked
    return client


async def _spoken(route: str, **kwargs) -> list:
    client = TTSClient("http://worker.test")
    if route == "synthesize":
        return [await client.synthesize("hi", **kwargs)]
    return [chunk async for chunk in getattr(client, route)("hi", **kwargs)]


def test_the_offline_engine_s_default_rate_is_the_voice_s_own_speed():
    assert tts_rate.rate_factor_from_wpm(DEFAULT_RATE) == 1.0
    assert tts_rate.rate_factor_from_wpm(DEFAULT_RATE * 2) == 2.0


def test_the_worker_and_the_backend_name_the_same_header():
    assert load_tts_worker_template({"RATE_APPLIED_HEADER"})["RATE_APPLIED_HEADER"] == tts_rate.RATE_APPLIED_HEADER


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["synthesize", "synthesize_stream", "stream_or_synthesize"])
async def test_the_client_forwards_the_rate(route):
    http = _http({"X-TTS-Rate": "1.5", "X-TTS-Stream-End": "1"})
    with patch("services.tts_client.get_http_client", return_value=http):
        assert await _spoken(route, rate=1.5) == [b"wav"]
    assert http.sent == [{"text": ["hi"], "rate": ["1.5"]}]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["synthesize", "synthesize_stream", "stream_or_synthesize"])
@pytest.mark.parametrize("rate", [None, 1.0])
async def test_the_voice_s_own_speed_is_not_sent_and_any_worker_serves_it(route, rate):
    http = _http({"X-TTS-Stream-End": "1"})
    with patch("services.tts_client.get_http_client", return_value=http):
        assert await _spoken(route, rate=rate) == [b"wav"]
    assert http.sent == [{"text": ["hi"]}]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["synthesize", "synthesize_stream", "stream_or_synthesize"])
async def test_a_worker_that_ignores_the_rate_is_reported_before_any_audio(route):
    with patch("services.tts_client.get_http_client", return_value=_http({"X-TTS-Stream-End": "1"})):
        with pytest.raises(tts_rate.TTSRateUnsupported, match="update the speech worker"):
            await _spoken(route, rate=1.5)


def test_the_worker_s_module_and_role_defaults_hold_the_one_range():
    defaults = project_root() / "autobot-slm-backend" / "ansible" / "roles" / "tts-worker" / "defaults" / "main.yml"
    role = yaml.safe_load(defaults.read_text(encoding="utf-8"))
    assert load_tts_stretch().SUPPORTED_RATES == SPEAKING_RATE_RANGE
    assert (role["tts_rate_min"], role["tts_rate_max"]) == SPEAKING_RATE_RANGE


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["synthesize", "synthesize_stream", "stream_or_synthesize"])
@pytest.mark.parametrize("rate", [0.4, 2.1, float("nan")])
async def test_the_client_refuses_a_rate_out_of_range_before_any_request(route, rate):
    http = _http({})
    with patch("services.tts_client.get_http_client", return_value=http):
        with pytest.raises(tts_rate.SpeechRateOutOfRange):
            await _spoken(route, rate=rate)
    assert http.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("rate", "wpm"), [(None, DEFAULT_RATE), (1.0, DEFAULT_RATE), (0.5, 75), (2.0, 300)])
async def test_the_offline_engine_is_asked_in_words_per_minute(stream, rate, wpm):
    provider = OfflineSpeechSynthesis()
    with patch("voice_processing.synthesis.offline.get_offline_speech_engine") as engine:
        engine.return_value.synthesize_wav = AsyncMock(return_value=b"wav")
        if stream:
            assert [chunk async for chunk in provider.stream_or_synthesize("hi", rate=rate)] == [b"wav"]
        else:
            assert await provider.synthesize("hi", rate=rate) == b"wav"
    engine.return_value.synthesize_wav.assert_called_once_with("hi", wpm)


@pytest.mark.asyncio
async def test_the_offline_engine_refuses_the_same_rates():
    with patch("voice_processing.synthesis.offline.get_offline_speech_engine") as engine:
        with pytest.raises(tts_rate.SpeechRateOutOfRange):
            await OfflineSpeechSynthesis().synthesize("hi", rate=2.1)
    engine.return_value.synthesize_wav.assert_not_called()
