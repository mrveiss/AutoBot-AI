# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Recognition by a server that speaks the OpenAI audio API, ``POST {base}/v1/audio/transcriptions`` (#23314).

Address and model id: ``voice_processing/speech_server.py``, set on the SLM. Vault credential, optional:
OPENAI_COMPATIBLE_STT_API_KEY. It is an external provider even on this host: it runs only while chosen (#18233).
"""

import asyncio
import json
import math
import os
import wave
from functools import partial
from pathlib import Path
from typing import Callable, List, Optional

import aiohttp

from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from autobot_shared.http_egress_guard import EGRESS_POLICY, EgressBlockedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.supported_languages import SUPPORTED_LANGUAGES
from voice_processing import speech_server
from voice_processing.providers import AUTO_LANGUAGE, ProviderFailed, ProviderUnavailable, TranscriptSegment
from voice_processing.providers.cloud.base import _DEFAULT_TIMEOUT, CloudSpeechProvider

logger = get_logger(__name__)

_NAME = "OpenAI-compatible speech server"

#: What the server's model takes is not known here; a language it lacks is its own error.
_LANGUAGES = (
    "af ar az be bg bn bs ca cs cy da de el en es et eu fa fi fr gl gu he hi hr hu hy id is it ja ka kk km kn ko "
    "lat lt lv mk ml mn mr ms mt my ne nl no pa pl ps pt ro ru si sk sl so sq sr sv sw ta te th tl tr uk ur uz vi "
    "yi zh"
).split()
#: ``verbose_json`` names the language in words.
_CODES_BY_NAME = {name.lower(): code for code, name in SUPPORTED_LANGUAGES.items()}


class _Refused(ProviderFailed):
    """HTTP 400 or 422: what a server that does not take ``verbose_json`` answers."""


def _seconds_of(audio_path: str) -> float:
    """The length of the WAV at *audio_path*, 0.0 when it cannot be measured. BLOCKING."""
    from media.audio.wav_reader import open_wav  # loads the audio package

    try:
        with open_wav(audio_path) as wav:
            return wav_duration_seconds(wav, file_bytes=os.path.getsize(audio_path))
    except (wave.Error, EOFError, OSError):
        return 0.0


def _read_audio(audio_path: str) -> bytes:
    """The recording, refused above the configured audio upload size. BLOCKING."""
    try:
        if os.path.getsize(audio_path) > int(env("AUTOBOT_AUDIO_UPLOAD_MAX_BYTES")):
            raise ProviderFailed(f"{_NAME}: the audio is above the size limit")
        return Path(audio_path).read_bytes()
    except OSError as exc:
        raise ProviderFailed(f"{_NAME}: the audio file could not be read") from exc


def _form(server: speech_server.SpeechServer, audio: bytes, language: Optional[str], shape: str) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("file", audio, filename="speech.wav", content_type="audio/wav")
    form.add_field("model", server.model_id)
    form.add_field("response_format", shape)
    if language:
        form.add_field("language", language)
    return form


async def _read_answer(response: aiohttp.ClientResponse) -> dict:
    """The JSON object of a 200 answer, bounded; anything else is the typed failure."""
    if response.status in (401, 403):
        raise ProviderUnavailable(f"{_NAME}: the server refused the key ({response.status})")
    if response.status in (400, 422):
        raise _Refused(f"{_NAME}: HTTP {response.status}")
    if response.status != 200:
        raise ProviderFailed(f"{_NAME}: HTTP {response.status}")
    body = await speech_server.read_bounded(response, int(env("AUTOBOT_STT_SERVER_ANSWER_MAX_BYTES")))
    if body is None:
        raise ProviderFailed(f"{_NAME}: the answer is above the size limit")
    answer = json.loads(body)
    if not isinstance(answer, dict):
        raise ProviderFailed(f"{_NAME}: unexpected answer")
    return answer


def _segment(item: dict, language: Optional[str]) -> TranscriptSegment:
    logprob = item.get("avg_logprob")
    text = item["text"]
    if not isinstance(text, str):
        raise TypeError("a segment without text")
    return TranscriptSegment(
        text=text.strip(),
        start_time=float(item["start"]),
        end_time=float(item["end"]),
        confidence=min(1.0, math.exp(logprob)) if logprob is not None else 0.0,
        language=language,
    )


def _segments(answer: dict, seconds: float, language: Optional[str]) -> List[TranscriptSegment]:
    """``verbose_json`` segments with their times; else the ``json`` text as one segment over the whole file."""
    timed, text = answer.get("segments"), answer.get("text")
    if isinstance(timed, list) and timed:
        return [_segment(item, language) for item in timed]
    if not isinstance(text, str):
        raise ProviderFailed(f"{_NAME}: unexpected answer")
    if not text.strip():
        return []
    return [TranscriptSegment(text.strip(), 0.0, seconds, 0.0, language)]


def _language_of(answer: dict) -> Optional[str]:
    """The code of the language the server says it heard; None for anything else."""
    said = answer.get("language")
    if not isinstance(said, str):
        return None
    said = said.strip().lower()
    return _CODES_BY_NAME.get(said) or (said if said in _LANGUAGES else None)


class SpeechServerProvider(CloudSpeechProvider):
    """Batch transcription by the configured server. The cloud base supplies the vault key; the key is optional."""

    _api_key_env = "OPENAI_COMPATIBLE_STT_API_KEY"  # pragma: allowlist secret
    diarizes = False
    detects_language = True

    @property
    def max_audio_seconds(self) -> float:
        """A longer file goes in pieces (``voice_processing/long_audio.py``)."""
        return float(env("AUTOBOT_AUDIO_DECODE_MAX_SECONDS"))

    @property
    def is_configured(self) -> bool:
        """True when an address and a model id are saved. BLOCKING file read."""
        return speech_server.read_server() is not None

    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Send the file to the configured server."""
        server = await asyncio.to_thread(speech_server.read_server)
        if server is None:
            raise ProviderUnavailable(f"{_NAME}: no address and model are configured")
        checked = await self._reachable_safely(server)
        audio = await asyncio.to_thread(_read_audio, audio_path)
        key = await asyncio.to_thread(self._resolve_key)
        code = None if language in (None, AUTO_LANGUAGE) else language.split("-")[0]
        code = "lv" if code == "lat" else code
        answer = await self._ask(server, audio, code, key, checked)
        seconds = await asyncio.to_thread(_seconds_of, audio_path)
        try:
            heard = code or _language_of(answer)
            return _segments(answer, float(answer.get("duration") or seconds), heard)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise ProviderFailed(f"{_NAME}: unexpected answer") from exc

    async def _reachable_safely(self, server: speech_server.SpeechServer) -> speech_server.CheckedServer:
        """The server's checked addresses. Any but a private one is reached over ``https`` only, key or none."""
        try:
            checked = await speech_server.checked_server(server.base_url)
        except EgressBlockedError as exc:
            logger.warning("%s could not be reached: %s", _NAME, type(exc).__name__)
            raise ProviderUnavailable(f"{_NAME}: the address could not be reached or is not allowed") from exc
        if checked is None:
            raise ProviderUnavailable(
                f"{_NAME}: the address is not on this host or a private network, so it needs https"
            )
        return checked

    async def _ask(
        self, server, audio: bytes, code: Optional[str], key: Optional[str], checked: speech_server.CheckedServer
    ) -> dict:
        """``verbose_json``, and once more as ``json`` where that is refused: the same server and engine.

        The shared client asks again whether this provider is still chosen before each body is sent.
        """
        try:
            return await self._post(checked, partial(_form, server, audio, code, "verbose_json"), key)
        except _Refused:
            return await self._post(checked, partial(_form, server, audio, code, "json"), key)

    async def _post(
        self, checked: speech_server.CheckedServer, form: Callable[[], aiohttp.FormData], key: Optional[str]
    ) -> dict:
        """One request through the shared client under the egress policy; no redirect is followed."""
        from autobot_shared.http_client import get_http_client

        async def attempt(url: str, arguments: dict) -> dict:
            async with get_http_client().tracked_request(
                "POST",
                url,
                data=form(),  # a form can be sent once
                timeout=_DEFAULT_TIMEOUT,
                guard_egress=EGRESS_POLICY,  # a server-chosen address: an administrator's setting
                **arguments,
            ) as response:
                return await _read_answer(response)

        headers = {"Authorization": self._auth_header(key)} if key else {}
        try:
            return await speech_server.at_checked_addresses(checked, "/v1/audio/transcriptions", headers, attempt)
        except (EgressBlockedError, aiohttp.ClientConnectorError) as exc:
            logger.warning("%s could not be reached: %s", _NAME, type(exc).__name__)
            raise ProviderUnavailable(f"{_NAME}: the address could not be reached or is not allowed") from exc
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            logger.warning("%s failed: %s", _NAME, type(exc).__name__)
            raise ProviderFailed(f"{_NAME}: the request failed") from exc

    @property
    def provider_name(self) -> str:
        return _NAME

    @property
    def supported_languages(self) -> List[str]:
        return list(_LANGUAGES)
