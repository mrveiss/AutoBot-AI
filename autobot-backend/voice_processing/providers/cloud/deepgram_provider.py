# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Deepgram cloud ASR adapter (Issue #10147).

Vault credential: DEEPGRAM_API_KEY
API:     Deepgram Listen REST API with diarize=true
Privacy: Audio is sent off-box, only while it is the chosen provider; a stored key is not a choice (#18233).
"""

from typing import BinaryIO, List, Optional

from autobot_shared.logging_manager import get_logger
from voice_processing.providers import (
    AUTO_LANGUAGE,
    ProviderFailed,
    ProviderMayHaveTaken,
    TranscriptSegment,
    failures_as_provider_failed,
)
from voice_processing.providers.cloud.base import (
    _UPLOAD_TIMEOUT,
    CloudSpeechProvider,
    recording_stream,
    service_address,
)

logger = get_logger(__name__)


class DeepgramProvider(CloudSpeechProvider):
    """Deepgram batch-transcription provider with built-in speaker diarization."""

    _api_key_env = "DEEPGRAM_API_KEY"
    detects_language = True

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio via Deepgram Listen API."""
        key = await self._ready_key(audio_path)
        with failures_as_provider_failed(self.provider_name):
            language = None if language == AUTO_LANGUAGE else language
            async with recording_stream(audio_path) as audio:
                return await self._call_api(audio, language, key)

    async def _call_api(self, audio: BinaryIO, language: Optional[str], key: str) -> List[TranscriptSegment]:
        """POST audio to Deepgram and parse the response."""
        params = {"diarize": "true", "punctuate": "true", "utterances": "false"}
        if language:
            params["language"] = language
        else:
            params["detect_language"] = "true"  # without it the service assumes English
        headers = {
            "Authorization": self._auth_header(key),
            "Content-Type": "audio/wav",
        }
        from autobot_shared.http_client import get_http_client

        async with get_http_client().tracked_request(
            "POST",
            service_address("AUTOBOT_DEEPGRAM_LISTEN_URL"),
            params=params,
            headers=headers,
            data=audio,
            timeout=_UPLOAD_TIMEOUT,
            guard_egress=False,  # public addresses only: the key and the recording go there
        ) as resp:
            if resp.status != 200:
                err = await resp.text()
                logger.error("DeepgramProvider: API error %d: %s", resp.status, err[:200])
                # 408 and 504: it had the recording, or part of it, and ran out of time
                failure = ProviderMayHaveTaken if resp.status in (408, 504) else ProviderFailed
                raise failure(f"Deepgram API error {resp.status}")
            data = await resp.json()
        return self._parse(data, language)

    def _parse(self, data: dict, language: Optional[str]) -> List[TranscriptSegment]:
        """Map Deepgram Listen JSON to TranscriptSegments."""
        segments: List[TranscriptSegment] = []
        channels = data.get("results", {}).get("channels", [])
        words = channels[0].get("alternatives", [{}])[0].get("words", []) if channels else []
        for w in words:
            speaker = f"SPEAKER_{int(w.get('speaker', 0)):02d}"
            segments.append(
                TranscriptSegment(
                    text=w.get("word", ""),
                    start_time=float(w.get("start", 0.0)),
                    end_time=float(w.get("end", 0.0)),
                    confidence=float(w.get("confidence", 0.0)),
                    language=language,
                    speaker=speaker,
                    words=[
                        {
                            "word": w.get("word", ""),
                            "start": float(w.get("start", 0.0)),
                            "end": float(w.get("end", 0.0)),
                        }
                    ],
                )
            )
        return segments

    @property
    def provider_name(self) -> str:
        return "Deepgram"

    @property
    def supported_languages(self) -> List[str]:
        return ["en", "de", "es", "fr", "it", "pt", "nl", "hi", "ja", "zh", "ru", "sv", "da", "fi", "ko"]
