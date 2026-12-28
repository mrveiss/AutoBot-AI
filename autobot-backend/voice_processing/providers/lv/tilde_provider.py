# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tilde Provider for Latvian Speech Recognition

Cloud-based Tilde ASR provider for Latvian language.
Part of Issue MVA-2185.
"""

import asyncio
import os
from pathlib import Path
from typing import List, Optional, Tuple

import aiohttp

from autobot_shared.logging_manager import get_logger
from voice_processing.providers import (
    ProviderFailed,
    ProviderUnavailable,
    SpeechProvider,
    TranscriptSegment,
    failures_as_provider_failed,
)

logger = get_logger(__name__)


class TildeProvider(SpeechProvider):
    """Tilde cloud ASR provider for Latvian speech recognition."""

    is_external = True  # audio is posted to the Tilde service
    #: No limit is published for this endpoint; a minute, as for Google, stays inside the call's timeout.
    max_audio_seconds = 60

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_url: Optional[str] = None,
    ):
        """Initialize Tilde provider.

        Args:
            api_key: Tilde API key (defaults to the vault's)
            api_url: Tilde API URL (defaults to env var or public endpoint)
        """
        self._explicit_key = api_key
        if not self.api_key:
            logger.debug("TILDE_API_KEY not in the vault - Tilde provider will not work. Store it on /secrets.")
        self.api_url = api_url or os.getenv("TILDE_API_URL", "https://api.tilde.com/v1/asr")

    def _resolve_key(self) -> Tuple[Optional[str], str]:
        """``(key, refusal)``: the explicit key, else the vault's current one on every call (#22628).

        An unreadable vault key is refused, never served from the environment (#18094): the refusal text
        is returned, not stored, so concurrent calls cannot see each other's. Synchronous: the first
        resolution in an unhydrated process reads the vault, so async callers run it off the event loop.
        """
        from services.provider_key_generation import rehydrate_if_changed
        from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

        rehydrate_if_changed()  # #24187: a key stored in another process since
        try:
            key = self._explicit_key or resolve_provider_key("TILDE_API_KEY", "")
        except VaultKeyUnavailableError as exc:
            logger.error("Tilde provider unavailable: %s", exc)
            return None, str(exc)
        return key or None, ""

    @property
    def api_key(self) -> Optional[str]:
        """The key :meth:`_resolve_key` returns; a rotation applies without a restart."""
        return self._resolve_key()[0]

    @api_key.setter
    def api_key(self, value: Optional[str]) -> None:
        """Set the explicit key; ``None`` means no explicit key, so the vault and env still resolve."""
        self._explicit_key = value

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio using Tilde ASR.

        Args:
            audio_path: Path to audio file
            language: Language hint (ignored for Tilde - Latvian only)

        Returns:
            List of transcript segments
        """
        # read once, off the loop (the first read may hydrate from the vault): a mid-call rotation
        # must not split one request across keys
        api_key, refusal = await asyncio.to_thread(self._resolve_key)
        if not api_key and refusal:
            raise ProviderUnavailable(f"Tilde: {refusal}")
        if not api_key:
            raise ProviderUnavailable("Tilde: TILDE_API_KEY not configured")
        if not os.path.exists(audio_path):
            raise ProviderFailed("Tilde: audio file not found")
        with failures_as_provider_failed(self.provider_name):
            audio_data = await asyncio.to_thread(Path(audio_path).read_bytes)
            segments = await self._call_tilde_api(audio_data, audio_path, api_key)
        logger.info("Tilde transcription completed: %d segments", len(segments))
        return segments

    def is_available(self) -> bool:
        """Tilde can run only with an API key."""
        return bool(self.api_key)

    @property
    def is_configured(self) -> bool:
        """The provider listing's name for :meth:`is_available`. BLOCKING: may read the vault."""
        return self.is_available()

    @staticmethod
    def _build_tilde_form(audio_data: bytes, audio_path: str) -> aiohttp.FormData:
        """Build the multipart form for a Tilde ASR request."""
        form = aiohttp.FormData()
        form.add_field("audio", audio_data, filename=os.path.basename(audio_path), content_type="audio/wav")
        form.add_field("language", "lv")
        form.add_field("format", "json")
        form.add_field("segments", "true")
        return form

    async def _call_tilde_api(self, audio_data: bytes, audio_path: str, api_key: str) -> List[TranscriptSegment]:
        """Call Tilde ASR API.

        Args:
            audio_data: Audio file bytes
            audio_path: Original file path (for filename)
            api_key: The key read once for this transcription

        Returns:
            List of transcript segments
        """
        form = self._build_tilde_form(audio_data, audio_path)
        headers = {"Authorization": f"Bearer {api_key}"}
        timeout = aiohttp.ClientTimeout(total=300)  # 5 minute timeout

        from autobot_shared.http_client import get_http_client

        async with get_http_client().tracked_request(
            "POST", self.api_url, data=form, headers=headers, timeout=timeout
        ) as response:
            if response.status != 200:
                error_text = await response.text()
                logger.error("Tilde API error %s: %s", response.status, error_text[:200])
                raise ProviderFailed(f"Tilde API error {response.status}")

            result = await response.json()
            return self._parse_tilde_response(result)

    def _parse_tilde_response(self, response: dict) -> List[TranscriptSegment]:
        """Parse Tilde API response into TranscriptSegments.

        Args:
            response: JSON response from Tilde API

        Returns:
            List of transcript segments
        """
        # Tilde format (assumed):
        # {
        #   "transcription": {
        #     "segments": [
        #       {
        #         "text": "...",
        #         "start": 0.0,
        #         "end": 1.5,
        #         "confidence": 0.95
        #       },
        #       ...
        #     ]
        #   }
        # }

        segments = []
        transcription = response.get("transcription", {})

        for seg in transcription.get("segments", []):
            segments.append(
                TranscriptSegment(
                    text=seg.get("text", ""),
                    start_time=seg.get("start", 0.0),
                    end_time=seg.get("end", 0.0),
                    confidence=seg.get("confidence", 0.0),
                    language="lv",
                )
            )

        return segments

    @property
    def provider_name(self) -> str:
        """Return provider name."""
        return "Tilde"

    @property
    def supported_languages(self) -> List[str]:
        """Return supported languages."""
        return ["lv", "lat"]  # Latvian
