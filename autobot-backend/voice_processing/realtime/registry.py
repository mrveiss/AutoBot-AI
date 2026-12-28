# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Realtime voice provider registry + config-driven selection (Issue #9025).

Mirrors ``voice_processing.providers.selection`` for the ASR tier:

- A provider map keyed by stable id.
- The active provider id comes from an in-process override (an administrator's
  choice) falling back to ``AUTOBOT_VOICE_REALTIME_PROVIDER`` (ssot_config).
- Audio leaves the host only for a cloud provider somebody explicitly chose
  (#17736): there is no default and no fallback, and a stored key is not a
  choice. ``get_active_realtime_provider`` refuses (503) when nothing is
  selected, the id is unknown or the selected provider is unconfigured.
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

logger = get_logger(__name__)

# Listing order only; no entry is a default.
_PROVIDER_MAP: dict[str, type[RealtimeVoiceProvider]] = {
    "openai": OpenAIRealtimeProvider,
    "gemini": GeminiLiveProvider,
    "elevenlabs": ElevenLabsConversationalProvider,
    "ultravox": UltravoxProvider,
}

# In-process per-conversation override (lost on restart; env is source of truth).
_active_override: Optional[str] = None


def _config_selected() -> str:
    """Return the configured realtime provider id, lower-cased."""
    cfg = get_config()
    return (getattr(cfg.misc, "voice_realtime_provider", "") or "").strip().lower()


def get_active_provider_id() -> str:
    """The chosen provider id (override > config), or "" when nobody chose one."""
    return (_active_override or _config_selected()).lower()


def set_active_provider(provider_id: Optional[str]) -> None:
    """Set the in-process active realtime provider override.

    Pass ``None`` to clear the override and fall back to the configured choice.
    Process-local — configure AUTOBOT_VOICE_REALTIME_PROVIDER for persistence.
    """
    global _active_override
    if provider_id is not None:
        normalized = provider_id.strip().lower()
        if normalized not in _PROVIDER_MAP:
            raise ValueError(f"Unknown realtime provider: {provider_id!r}. Valid: {list(_PROVIDER_MAP)}")
        _active_override = normalized
    else:
        _active_override = None
    logger.info("Active realtime voice provider set to: %s", _active_override or "(configured choice)")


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
