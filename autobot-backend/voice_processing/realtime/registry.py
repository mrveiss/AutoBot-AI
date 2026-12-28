# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Realtime voice provider registry + config-driven selection (Issue #9025).

Mirrors ``voice_processing.providers.selection`` for the ASR tier:

- A provider map keyed by stable id.
- The active provider id is an administrator's saved switch, else
  ``AUTOBOT_VOICE_REALTIME_PROVIDER`` (ssot_config). The switch is kept in the
  shared settings file, so every worker reads the same one and it survives a
  restart (#23708). When it cannot be read, no provider is selected.
- Audio leaves the host only for a cloud provider somebody explicitly chose
  (#17736): there is no default and no fallback, and a stored key is not a
  choice. ``get_active_realtime_provider`` refuses (503) when nothing is
  selected, the id is unknown, the selected provider is unconfigured or the
  saved switch cannot be read.
"""

from __future__ import annotations

from typing import Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import get_config
from voice_processing.realtime.base import RealtimeProviderError, RealtimeVoiceProvider
from voice_processing.realtime.openai_provider import OpenAIRealtimeProvider
from voice_processing.realtime.seam import (
    ElevenLabsConversationalProvider,
    GeminiLiveProvider,
    UltravoxProvider,
)
from voice_processing.saved_choice import SavedChoiceUnreadable, read_choice, write_choice

logger = get_logger(__name__)

# Listing order only; no entry is a default.
_PROVIDER_MAP: dict[str, type[RealtimeVoiceProvider]] = {
    "openai": OpenAIRealtimeProvider,
    "gemini": GeminiLiveProvider,
    "elevenlabs": ElevenLabsConversationalProvider,
    "ultravox": UltravoxProvider,
}

#: Where an administrator's switch is saved; empty means cleared, so the configured choice applies.
_SETTING = "voice_realtime.provider"


def _config_selected() -> str:
    """Return the configured realtime provider id, lower-cased."""
    cfg = get_config()
    return (getattr(cfg.misc, "voice_realtime_provider", "") or "").strip().lower()


def get_active_provider_id() -> str:
    """The chosen provider id (saved switch > config), or "" when nobody chose one or the switch is unreadable.

    BLOCKING file read.
    """
    try:
        saved = read_choice(_SETTING)
    except SavedChoiceUnreadable as exc:
        logger.error("The saved realtime voice provider could not be read; none is used: %s", exc)
        return ""
    return (saved or _config_selected()).strip().lower()


def set_active_provider(provider_id: Optional[str]) -> None:
    """Save an administrator's switch for every worker; None clears it, back to the configured choice. BLOCKING."""
    normalized = ""
    if provider_id is not None:
        normalized = provider_id.strip().lower()
        if normalized not in _PROVIDER_MAP:
            raise ValueError(f"Unknown realtime provider: {provider_id!r}. Valid: {list(_PROVIDER_MAP)}")
    write_choice(_SETTING, normalized)
    logger.info("Active realtime voice provider set to: %s", normalized or "(configured choice)")


def get_provider_by_id(provider_id: str) -> Optional[RealtimeVoiceProvider]:
    """Instantiate a provider by id, or None when the id is unknown."""
    cls = _PROVIDER_MAP.get(provider_id.lower())
    return cls() if cls else None


def get_active_realtime_provider() -> RealtimeVoiceProvider:
    """The chosen, configured realtime provider; never a substitute for it.

    Raises:
        RealtimeProviderError: status 503 when nothing is selected, the id is
            unknown, or the selected provider is unconfigured.
    """
    selected_id = get_active_provider_id()
    provider = get_provider_by_id(selected_id)
    if provider is None or not provider.is_configured:
        raise RealtimeProviderError(f"No usable realtime provider is selected (selected: {selected_id!r})", status=503)
    return provider


def list_realtime_providers() -> list[dict]:
    """Return JSON-safe metadata for every realtime provider (never credentials)."""
    return [cls().describe() for cls in _PROVIDER_MAP.values()]
