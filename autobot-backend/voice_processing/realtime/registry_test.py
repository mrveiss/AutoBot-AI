# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for the multi-provider realtime voice registry + selection (#9025).

Scenarios:
  - nothing selected, an unknown id and an unconfigured selection are refused
    and never reach OpenAI, even with an OpenAI key present (#17736)
  - config / the saved switch selects a provider
  - the OpenAI provider's negotiate() proxies the SDP offer (provider I/O mocked)
  - an unconfigured provider's negotiate() raises 503
  - seam providers report configured state honestly and refuse cleanly (503)
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.helpers._voice_realtime_fakes import saved_switch_in_memory
from voice_processing.realtime import registry
from voice_processing.realtime.base import RealtimeProviderError, RealtimeTransport
from voice_processing.realtime.openai_provider import OpenAIRealtimeProvider
from voice_processing.realtime.seam import GeminiLiveProvider


@pytest.fixture(autouse=True)
def _no_saved_switch(monkeypatch):
    """Each test starts with no saved switch, kept in memory."""
    saved_switch_in_memory(monkeypatch)


# ── selection / registry resolution ───────────────────────────────────────────


def _configured(provider_id: str):
    cfg = MagicMock()
    cfg.misc.voice_realtime_provider = provider_id
    return patch.object(registry, "get_config", return_value=cfg)


def test_a_configured_choice_is_used():
    with _configured("openai"), patch.object(OpenAIRealtimeProvider, "_api_key", return_value="sk-test"):
        assert isinstance(registry.get_active_realtime_provider(), OpenAIRealtimeProvider)


def test_the_shipped_setting_selects_nothing():
    from autobot_shared.ssot_config import MiscConfig

    assert MiscConfig.model_fields["voice_realtime_provider"].default == ""


@pytest.mark.parametrize("selected", ["", "nonsense", "gemini"], ids=["nothing", "unknown", "unconfigured"])
@pytest.mark.asyncio
async def test_no_usable_choice_sends_nothing_anywhere(selected):
    from fastapi import HTTPException

    from api.realtime_session import create_realtime_session
    from autobot_shared.http_client import get_http_client

    with (
        _configured(selected),
        patch.object(OpenAIRealtimeProvider, "_api_key", return_value="sk-test"),
        patch.object(GeminiLiveProvider, "is_configured", new=False),
        patch.object(get_http_client(), "tracked_request") as sent,
    ):
        with pytest.raises(HTTPException) as refused:
            await create_realtime_session(sdp="v=0", session="{}", provider=selected, current_user={"user_id": "u1"})
    assert refused.value.status_code == 503
    sent.assert_not_called()


def test_override_selects_provider():
    registry.set_active_provider("gemini")
    assert registry.get_active_provider_id() == "gemini"


def test_unknown_override_raises():
    with pytest.raises(ValueError):
        registry.set_active_provider("does-not-exist")


def test_list_realtime_providers_metadata_no_secrets():
    providers = registry.list_realtime_providers()
    ids = {p["id"] for p in providers}
    assert {"openai", "gemini", "elevenlabs", "ultravox"} <= ids
    for p in providers:
        assert set(p) == {
            "id",
            "name",
            "configured",
            "transport",
            "supports_tools",
            "supports_audio_output",
            "supports_cost_tracking",
        }


# ── OpenAI provider dispatch (provider I/O mocked) ─────────────────────────────


def _mock_http_response(status: int, body: bytes):
    """Return a mock aiohttp response, itself the tracked_request() async CM."""
    resp = MagicMock()
    resp.status = status
    resp.read = AsyncMock(return_value=body)
    resp_cm = MagicMock()
    resp_cm.__aenter__ = AsyncMock(return_value=resp)
    resp_cm.__aexit__ = AsyncMock(return_value=False)
    return resp_cm


@pytest.mark.asyncio
async def test_openai_negotiate_proxies_offer():
    from autobot_shared.http_client import get_http_client

    provider = OpenAIRealtimeProvider()
    answer = b"v=0\r\nsdp-answer\r\n"
    manager = get_http_client()
    with (
        patch.object(OpenAIRealtimeProvider, "_api_key", return_value="sk-test"),
        patch.object(manager, "tracked_request", return_value=_mock_http_response(200, answer)),
    ):
        result = await provider.negotiate(offer="v=0", session_config="{}", session_id="sid")
    assert result.answer == answer
    assert result.media_type == "application/sdp"
    assert provider.capabilities.transport is RealtimeTransport.WEBRTC


@pytest.mark.asyncio
async def test_openai_negotiate_unconfigured_raises_503():
    provider = OpenAIRealtimeProvider()
    with patch.object(OpenAIRealtimeProvider, "_api_key", return_value=""):
        with pytest.raises(RealtimeProviderError) as exc:
            await provider.negotiate(offer="v=0", session_config="{}", session_id="sid")
    assert exc.value.status == 503


@pytest.mark.asyncio
async def test_openai_negotiate_upstream_500_maps_502():
    from autobot_shared.http_client import get_http_client

    provider = OpenAIRealtimeProvider()
    manager = get_http_client()
    with (
        patch.object(OpenAIRealtimeProvider, "_api_key", return_value="sk-test"),
        patch.object(manager, "tracked_request", return_value=_mock_http_response(500, b"boom")),
    ):
        with pytest.raises(RealtimeProviderError) as exc:
            await provider.negotiate(offer="v=0", session_config="{}", session_id="sid")
    assert exc.value.status == 502


# ── seam providers refuse cleanly ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_seam_provider_refuses_with_503():
    provider = GeminiLiveProvider()
    with pytest.raises(RealtimeProviderError) as exc:
        await provider.negotiate(offer="x", session_config="{}", session_id="sid")
    assert exc.value.status == 503


def test_seam_provider_configured_reflects_the_vault(monkeypatch):
    """The seam reads its credential from the System vault, not os.environ (#23169)."""
    import services.provider_key_vault as vault

    monkeypatch.setattr(vault, "_vault_state", vault.VAULT_REACHABLE)
    monkeypatch.setattr(vault, "_hydrated_keys", {"GEMINI_API_KEY": "k"})
    assert GeminiLiveProvider().is_configured is True
    monkeypatch.setattr(vault, "_hydrated_keys", {})
    assert GeminiLiveProvider().is_configured is False
