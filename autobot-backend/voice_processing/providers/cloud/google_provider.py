# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Google Cloud STT v2 adapter (Issue #10147).

Vault credential: GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON (the service-account JSON itself, no key file on disk;
         distinct from the SDK's GOOGLE_APPLICATION_CREDENTIALS key-file path, which this module never reads)
API:     google-cloud-speech v2 (SpeechClient) with DiarizationConfig
Privacy: Audio is sent to Google's Cloud — opt-in only.

Import guard: if google-cloud-speech is absent, is_configured returns False
and the class is never registered.  Pattern mirrors diarization_service.py.
"""

import asyncio
import json
import logging
from typing import List, Optional

from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from voice_processing.providers import (
    ProviderFailed,
    TranscriptSegment,
    confirm_still_chosen,
    failures_as_provider_failed,
)
from voice_processing.providers.cloud.base import CloudSpeechProvider

logger = get_logger(__name__)

# Guarded import — google-cloud-speech is optional
_google_available = False
try:
    from google.cloud import speech as _google_speech  # type: ignore[import]

    _google_available = True
except ImportError:
    _google_speech = None  # module attribute always defined so callers/patchers can reference it
    logger.warning("google-cloud-speech not installed — GoogleSpeechProvider will not be available.")


def _service_account_info(key: Optional[str]) -> Optional[dict]:
    """The parsed service-account JSON object in *key*, or None when it is not one (a path, bad JSON, wrong type)."""
    try:
        info = json.loads(key or "")
    except ValueError:
        return None
    return info if isinstance(info, dict) and info.get("type") == "service_account" else None


async def _allow_send() -> None:
    """Raise unless audio may go to Google: the user chose it (a stored credential is not a choice, #18233),
    and the egress policy allows the SDK's host, checked here because the SDK bypasses the guarded fetch."""
    from voice_processing.providers.selection import get_active_asr_provider_id

    if await asyncio.to_thread(get_active_asr_provider_id) != "google":
        raise ProviderFailed("Google Cloud STT is not the chosen provider; no audio was sent")
    host = getattr(getattr(_google_speech, "SpeechClient", None), "DEFAULT_ENDPOINT", "")
    await assert_egress_policy(f"https://{host}")


class GoogleSpeechProvider(CloudSpeechProvider):
    """Google Cloud Speech-to-Text v2 with speaker diarization."""

    # Google uses a service-account JSON, not a simple API key: the vault holds the JSON text.
    _api_key_env = "GOOGLE_SPEECH_SERVICE_ACCOUNT_JSON"  # pragma: allowlist secret  # nosec B105

    def _usable(self, key: Optional[str]) -> bool:
        """True only when the google lib is present AND *key* is a service-account JSON object (never logs it)."""
        if not _google_available or not key:
            return False
        if _service_account_info(key) is None:
            log_once(
                logger,
                logging.ERROR,
                f"invalid:{self._api_key_env}",
                "GoogleSpeechProvider: vault value %s is not a service-account JSON object; provider unconfigured",
                self._api_key_env,
            )
            return False
        return True

    @staticmethod
    def _build_client(key: str):
        """A SpeechClient built from the vaulted service-account JSON *key* (no key file on disk)."""
        from google.oauth2 import service_account  # type: ignore[import]

        try:
            creds = service_account.Credentials.from_service_account_info(_service_account_info(key))
        except Exception as exc:  # the message may quote credential fields: report the type only
            raise ProviderFailed(
                f"Google Cloud STT: service-account credential rejected ({type(exc).__name__})"
            ) from exc
        return _google_speech.SpeechClient(credentials=creds)  # type: ignore[union-attr]

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio via Google Cloud STT v2 in a thread pool."""
        key = await self._ready_key(audio_path)
        with failures_as_provider_failed(self.provider_name):
            await _allow_send()
            # to_thread, not run_in_executor: the thread needs this call's context for confirm_still_chosen
            return await asyncio.to_thread(self._sync_transcribe, audio_path, language, key)

    def _sync_transcribe(self, audio_path: str, language: Optional[str], key: str) -> List[TranscriptSegment]:
        """Blocking Google STT call (run in thread pool)."""
        lang = language or "en-US"
        with open(audio_path, "rb") as fh:
            audio_bytes = fh.read()

        client = self._build_client(key)
        audio = _google_speech.RecognitionAudio(content=audio_bytes)  # type: ignore[union-attr]
        diarization_config = _google_speech.SpeakerDiarizationConfig(  # type: ignore[union-attr]
            enable_speaker_diarization=True,
            min_speaker_count=1,
            max_speaker_count=6,
        )
        config = _google_speech.RecognitionConfig(  # type: ignore[union-attr]
            encoding=_google_speech.RecognitionConfig.AudioEncoding.LINEAR16,  # type: ignore[union-attr]
            language_code=lang,
            diarization_config=diarization_config,
            enable_word_time_offsets=True,
        )
        confirm_still_chosen(self.provider_name)  # after the egress check, the queue and the client build
        response = client.recognize(config=config, audio=audio)
        return self._parse(response, language)

    def _parse(self, response: object, language: Optional[str]) -> List[TranscriptSegment]:
        """Map Google STT response words to TranscriptSegments."""
        segments: List[TranscriptSegment] = []
        results = getattr(response, "results", [])
        if not results:
            return segments
        # The last result contains full diarization info
        words = results[-1].alternatives[0].words
        for w in words:
            speaker = f"SPEAKER_{int(getattr(w, 'speaker_tag', 0)):02d}"
            start = w.start_time.total_seconds() if hasattr(w.start_time, "total_seconds") else 0.0
            end = w.end_time.total_seconds() if hasattr(w.end_time, "total_seconds") else 0.0
            segments.append(
                TranscriptSegment(
                    text=w.word,
                    start_time=float(start),
                    end_time=float(end),
                    confidence=float(getattr(w, "confidence", 0.0)),
                    language=language,
                    speaker=speaker,
                )
            )
        return segments

    @property
    def provider_name(self) -> str:
        return "Google Cloud STT"

    @property
    def supported_languages(self) -> List[str]:
        return [
            "en",
            "en-US",
            "en-GB",
            "de",
            "es",
            "fr",
            "it",
            "pt",
            "nl",
            "hi",
            "ja",
            "zh",
            "ko",
            "ru",
            "lv",
            "pl",
            "sv",
            "da",
            "fi",
            "tr",
        ]
