# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Follow-up realtime provider seams (Issue #9025).

These declare the extension points for additional realtime voice providers
named in the AC (Gemini Live, ElevenLabs Conversational, Ultravox). They are
NOT fake implementations: each reports ``is_configured`` honestly from its
credential in the System vault (#23169) and raises ``RealtimeProviderError`` (503) from negotiate()
until the concrete upstream handshake is wired in a follow-up.

This keeps the registry/selection/UI surface complete (providers appear with
their capabilities + configured state) without shipping broken impls. Wiring a
provider = replace its ``negotiate()`` body with the real handshake; the rest
of the architecture is unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from voice_processing.realtime.base import (
    RealtimeCapabilities,
    RealtimeNegotiation,
    RealtimeProviderError,
    RealtimeTransport,
    RealtimeVoiceProvider,
)

logger = get_logger(__name__)


class _SeamProvider(RealtimeVoiceProvider):
    """Base for not-yet-wired realtime providers.

    Subclasses set provider_id, a display name, a credential env var and a
    transport. negotiate() refuses cleanly until the upstream is implemented.
    """

    _display_name: str = ""
    _credential_env: str = ""
    _transport: RealtimeTransport = RealtimeTransport.WEBSOCKET
    _supports_cost_tracking: bool = False

    @property
    def provider_name(self) -> str:
        return self._display_name

    @property
    def is_configured(self) -> bool:
        """Configured when the System vault holds the credential; these names have no environment path (#23169)."""
        from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

        if not self._credential_env:
            return False
        try:
            return bool(resolve_provider_key(self._credential_env, ""))
        except VaultKeyUnavailableError as exc:  # reported unconfigured, like the OpenAI provider (#18094)
            # Once per provider: every listing poll reads is_configured, and the vault logs each refusal itself.
            log_once(
                logger,
                logging.ERROR,
                f"realtime-seam-unavailable:{self.provider_id}",
                "%s unavailable: %s",
                self._display_name,
                exc,
            )
            return False

    @property
    def capabilities(self) -> RealtimeCapabilities:
        return RealtimeCapabilities(
            transport=self._transport,
            supports_tools=True,
            supports_audio_output=True,
            supports_cost_tracking=self._supports_cost_tracking,
        )

    async def negotiate(
        self,
        *,
        offer: str,
        tools: list[dict[str, Any]],
        session_id: str,
        model: str | None = None,
    ) -> RealtimeNegotiation:
        logger.warning(
            "Realtime provider %r selected but its upstream handshake is not yet implemented (#9025 follow-up)",
            self.provider_id,
        )
        raise RealtimeProviderError(
            f"Realtime provider '{self.provider_id}' is not yet available — wire its upstream handshake (#9025).",
            status=503,
        )


class GeminiLiveProvider(_SeamProvider):
    """Gemini Live realtime provider seam (AC stretch goal)."""

    provider_id = "gemini"
    _display_name = "Gemini Live"
    _credential_env = "GEMINI_API_KEY"
    _transport = RealtimeTransport.WEBSOCKET
    _supports_cost_tracking = True


class ElevenLabsConversationalProvider(_SeamProvider):
    """ElevenLabs Conversational AI realtime provider seam."""

    provider_id = "elevenlabs"
    _display_name = "ElevenLabs Conversational"
    _credential_env = "ELEVENLABS_API_KEY"
    _transport = RealtimeTransport.WEBSOCKET


class UltravoxProvider(_SeamProvider):
    """Ultravox realtime provider seam."""

    provider_id = "ultravox"
    _display_name = "Ultravox"
    _credential_env = "ULTRAVOX_API_KEY"
    _transport = RealtimeTransport.WEBSOCKET
