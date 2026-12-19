# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Cloud Speech Provider base class (Issue #10147).

All cloud ASR adapters extend CloudSpeechProvider which:
- Resolves its API key from the secrets vault on every use (fail-soft when absent)
- Sets diarizes=True so the orchestrator can skip local Pyannote
- Exposes _DEFAULT_TIMEOUT, the long (600s) per-request timeout subclasses
  pass to autobot_shared.http_client.get_http_client().tracked_request()
  for audio upload/poll calls (#12979) — no private per-provider session.
"""

import os
from abc import abstractmethod
from typing import List, Optional

import aiohttp

from autobot_shared.logging_manager import get_logger
from voice_processing.providers import ProviderFailed, ProviderUnavailable, SpeechProvider, TranscriptSegment

logger = get_logger(__name__)

_DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=30)


class CloudSpeechProvider(SpeechProvider):
    """Base for cloud ASR providers that return speaker-diarized segments.

    Privacy note: audio is sent off-box to a third-party API. This tier is
    opt-in — a provider is only registered when its API key is present.
    """

    #: vault credential name (in ``VAULT_RESOLVED_CREDENTIAL_NAMES``) that holds the API key for this provider
    _api_key_env: str = ""

    #: audio is sent to a third-party API
    is_external: bool = True

    #: cloud providers always return speaker labels
    diarizes: bool = True

    @property
    def _api_key(self) -> Optional[str]:
        """The vault's current key for ``_api_key_env``, resolved on every read so a rotation needs no restart.

        Env is never read here (#23409): it reaches the vault only through the human-approved env-keys import.
        An unreadable vault key is refused (``None``), never served from the environment.
        """
        if not self._api_key_env:
            return None
        from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

        try:
            return resolve_provider_key(self._api_key_env, "") or None
        except VaultKeyUnavailableError as exc:
            logger.error("%s: vault key %s unavailable: %s", self.__class__.__name__, self._api_key_env, exc)
            return None

    @property
    def is_configured(self) -> bool:
        """True when the vault holds the API key."""
        return bool(self._api_key)

    def is_available(self) -> bool:
        """A cloud provider can run only when configured (key or credentials present)."""
        return self.is_configured

    def _require_ready(self, audio_path: str) -> None:
        """Raise the typed failure for a missing key or audio file (never ``[]``)."""
        if not self.is_configured:
            raise ProviderUnavailable(f"{self.provider_name}: not configured")
        if not os.path.exists(audio_path):
            raise ProviderFailed(f"{self.provider_name}: audio file not found")

    @abstractmethod
    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio; return segments with .speaker set."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Human-readable provider name."""

    @property
    @abstractmethod
    def supported_languages(self) -> List[str]:
        """BCP-47 language codes this provider supports."""

    # ── shared helpers ────────────────────────────────────────────────────────

    def _auth_header(self) -> str:
        """Return 'Bearer <key>' auth header value."""
        return f"Bearer {self._api_key}"
