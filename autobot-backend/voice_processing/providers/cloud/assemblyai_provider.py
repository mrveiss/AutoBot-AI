# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AssemblyAI cloud ASR adapter (Issue #10147).

Vault credential: ASSEMBLYAI_API_KEY
API:     AssemblyAI v2 upload → submit (speaker_labels=true) → poll
Privacy: Audio is sent off-box, only while it is the chosen provider; a stored key is not a choice (#18233).
"""

import asyncio
from typing import BinaryIO, List, Optional

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from voice_processing.providers import (
    AUTO_LANGUAGE,
    ProviderFailed,
    ProviderMayHaveTaken,
    TranscriptSegment,
    failures_as_provider_failed,
)
from voice_processing.providers.cloud.base import (
    _DEFAULT_TIMEOUT,
    _UPLOAD_TIMEOUT,
    CloudSpeechProvider,
    answer_seconds,
    recording_stream,
    service_address,
)

logger = get_logger(__name__)

_POLL_INTERVAL = 3.0


def _api_request(method: str, path: str, *, timeout=_DEFAULT_TIMEOUT, **kwargs):
    """A request to the configured service; public addresses only, as the key and the recording go there."""
    url = f"{service_address('AUTOBOT_ASSEMBLYAI_BASE_URL').rstrip('/')}/{path}"
    return get_http_client().tracked_request(method, url, timeout=timeout, guard_egress=False, **kwargs)


def _timed_words(words: Optional[list]) -> Optional[List[dict]]:
    """An utterance's ``words`` (times in milliseconds) as ours; None unless every word has text and both times."""
    if not words or not all(w.get("text") and w.get("start") is not None and w.get("end") is not None for w in words):
        return None
    return [{"word": w["text"], "start": w["start"] / 1000.0, "end": w["end"] / 1000.0} for w in words]


class AssemblyAIProvider(CloudSpeechProvider):
    """AssemblyAI batch-transcription provider with speaker diarization."""

    _api_key_env = "ASSEMBLYAI_API_KEY"
    detects_language = True

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Upload, submit, poll AssemblyAI; return diarized segments."""
        language = None if language == AUTO_LANGUAGE else language
        key = await self._ready_key(audio_path)
        with failures_as_provider_failed(self.provider_name):
            async with recording_stream(audio_path) as audio:
                upload_url = await self._upload(audio, key)
            wait = await answer_seconds(audio_path)
            transcript_id = await self._submit(upload_url, language, key)
            return await self._follow(transcript_id, language, key, wait)

    async def _follow(self, transcript_id: str, language: Optional[str], key: str, wait: float) -> list:
        """:meth:`_poll` of a submitted job: one that cannot be followed may still be running there."""
        try:
            return await self._poll(transcript_id, language, key, wait)
        except ProviderFailed:
            raise
        except Exception as exc:
            raise ProviderMayHaveTaken(f"AssemblyAI job could not be followed: {type(exc).__name__}") from exc

    @staticmethod
    def _headers(key: str) -> dict:
        return {"authorization": key, "content-type": "application/json"}

    async def _upload(self, audio: BinaryIO, key: str) -> str:
        """Upload raw audio, read from disk in blocks, and return the AssemblyAI upload_url."""
        headers = {"authorization": key, "content-type": "application/octet-stream"}
        async with _api_request("POST", "upload", headers=headers, data=audio, timeout=_UPLOAD_TIMEOUT) as resp:
            if resp.status != 200:
                raise RuntimeError(f"AssemblyAI upload failed: {resp.status}")
            data = await resp.json()
        return data["upload_url"]

    async def _submit(self, upload_url: str, language: Optional[str], key: str) -> str:
        """Submit transcription job with speaker_labels; return transcript id."""
        payload: dict = {"audio_url": upload_url, "speaker_labels": True}
        if language:
            payload["language_code"] = language
        else:
            payload["language_detection"] = True
        async with _api_request("POST", "transcript", headers=self._headers(key), json=payload) as resp:
            if resp.status != 200:
                raise RuntimeError(f"AssemblyAI submit failed: {resp.status}")
            data = await resp.json()
        return data["id"]

    async def _poll(
        self, transcript_id: str, language: Optional[str], key: str, wait: float
    ) -> List[TranscriptSegment]:
        """Poll until complete, for *wait* seconds at most; return parsed segments."""
        elapsed = 0.0
        while elapsed < wait:
            async with _api_request("GET", f"transcript/{transcript_id}", headers=self._headers(key)) as resp:
                if resp.status != 200:
                    raise ProviderMayHaveTaken(f"AssemblyAI poll failed: {resp.status}")
                data = await resp.json()
            status = data.get("status")
            if status == "completed":
                return self._parse(data, language)
            if status == "error":
                logger.error("AssemblyAIProvider: job error: %s", data.get("error"))
                raise ProviderFailed("AssemblyAI job ended in error")
            await asyncio.sleep(_POLL_INTERVAL)
            elapsed += _POLL_INTERVAL
        logger.error("AssemblyAIProvider: poll timeout after %.0fs", wait)
        raise ProviderMayHaveTaken(f"AssemblyAI poll timed out after {wait:.0f}s")

    def _parse(self, data: dict, language: Optional[str]) -> List[TranscriptSegment]:
        """Map AssemblyAI utterances to TranscriptSegments."""
        segments: List[TranscriptSegment] = []
        for utt in data.get("utterances") or []:
            speaker = f"SPEAKER_{utt.get('speaker', 'A')}"
            segments.append(
                TranscriptSegment(
                    text=utt.get("text", ""),
                    start_time=utt.get("start", 0) / 1000.0,
                    end_time=utt.get("end", 0) / 1000.0,
                    confidence=float(utt.get("confidence", 0.0)),
                    language=language,
                    speaker=speaker,
                    words=_timed_words(utt.get("words")),
                )
            )
        return segments

    @property
    def provider_name(self) -> str:
        return "AssemblyAI"

    @property
    def supported_languages(self) -> List[str]:
        return ["en", "de", "es", "fr", "it", "pt", "nl", "hi", "ja", "zh", "fi", "ko", "pl", "ru", "tr", "uk"]
