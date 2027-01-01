# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Cloud Speech Provider base class (Issue #10147).

All cloud ASR adapters extend CloudSpeechProvider which:
- Resolves its API key from the secrets vault on every use (fail-soft when absent)
- Sets diarizes=True so the orchestrator can skip local Pyannote
- Exposes the timeouts subclasses pass to
  autobot_shared.http_client.get_http_client().tracked_request() (#12979) — no private per-provider session.
  A request that carries the recording has no total limit: recording_stream stops it when it stalls (#23731).
"""

import asyncio
import contextlib
import logging
import os
from abc import abstractmethod
from typing import AsyncIterator, BinaryIO, List, Optional
from urllib.parse import urlsplit

import aiohttp

from autobot_shared.env_registry import REGISTRY, env
from autobot_shared.env_utils import blank_to_none
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from voice_processing.providers import ProviderFailed, ProviderUnavailable, SpeechProvider, TranscriptSegment

logger = get_logger(__name__)

#: For a request that carries no audio.
_DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=600, connect=30)
#: For a request that carries the recording, inside :func:`recording_stream`.
_UPLOAD_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=30)


def service_address(setting: str) -> str:
    """The address in *setting*, its default when blank; HTTPS only, as the key and the recording go there."""
    address = blank_to_none(env(setting)) or REGISTRY[setting].default
    if urlsplit(address).scheme != "https":
        raise ProviderFailed(f"{setting} must be an https address")
    return address


async def answer_seconds(audio_path: str) -> float:
    """How long the service may take over *audio_path* once it has it: longer for a longer recording."""
    from media.audio.input_length import wav_seconds  # loads the audio stack

    seconds = await asyncio.to_thread(wav_seconds, audio_path) or 0.0
    least = env("AUTOBOT_STT_CLOUD_WAIT_SECONDS")
    return max(least, seconds * env("AUTOBOT_STT_CLOUD_WAIT_PER_AUDIO_SECOND"))


async def _follow_sending(audio: BinaryIO, limit: asyncio.Timeout, stall: float, answer: float) -> None:
    """Move *limit* on while *audio* is being read for sending; once all of it is read, allow *answer*."""
    loop = asyncio.get_running_loop()
    size = (await asyncio.to_thread(os.fstat, audio.fileno())).st_size
    sent = 0
    with contextlib.suppress(ValueError):  # closed: the request is done with it
        while (position := await asyncio.to_thread(audio.tell)) < size:
            if position > sent:
                sent = position
                limit.reschedule(loop.time() + stall)
            await asyncio.sleep(stall / 10)
    limit.reschedule(loop.time() + answer)


@contextlib.asynccontextmanager
async def recording_stream(audio_path: str) -> AsyncIterator[BinaryIO]:
    """*audio_path* opened off the loop, for a request body read from disk in blocks (#23731).

    There is no total limit on the block: it raises ``TimeoutError`` when the sending stalls, or when the answer
    to all of it takes longer than :func:`answer_seconds`.
    """
    stall, answer = env("AUTOBOT_STT_CLOUD_STALL_SECONDS"), await answer_seconds(audio_path)
    handle = await asyncio.to_thread(open, audio_path, "rb")
    try:
        async with asyncio.timeout(stall) as limit:
            watch = asyncio.create_task(_follow_sending(handle, limit, stall, answer))
            try:
                yield handle
            finally:
                watch.cancel()
    finally:
        handle.close()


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

    def _resolve_key(self) -> Optional[str]:
        """The vault's current key for ``_api_key_env``, read once per call so a rotation needs no restart.

        Synchronous and possibly blocking (the first read in an unhydrated process hydrates from the vault):
        async callers run it with ``asyncio.to_thread``. Env is never read (#23409). An unreadable vault key is
        refused (``None``), never served from the environment, and logged once per name, not on every poll.
        """
        if not self._api_key_env:
            return None
        from services.provider_key_generation import rehydrate_if_changed
        from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

        rehydrate_if_changed()  # #24187: a key stored in another process since
        try:
            return resolve_provider_key(self._api_key_env, "") or None
        except VaultKeyUnavailableError as exc:
            log_once(
                logger,
                logging.ERROR,
                f"unavailable:{self._api_key_env}",
                "%s: vault key %s unavailable: %s",
                self.__class__.__name__,
                self._api_key_env,
                exc,
            )
            return None

    def _usable(self, key: Optional[str]) -> bool:
        """Whether *key* (from :meth:`_resolve_key`) lets this provider run; subclasses may validate its shape."""
        return bool(key)

    @property
    def is_configured(self) -> bool:
        """True when the vault holds a usable key. Blocking: call it off the event loop."""
        return self._usable(self._resolve_key())

    def is_available(self) -> bool:
        """A cloud provider can run only when configured (key or credentials present)."""
        return self.is_configured

    async def _ready_key(self, audio_path: str) -> str:
        """The key for this call, resolved once off the event loop, or the typed failure (never ``[]``)."""
        key = await asyncio.to_thread(self._resolve_key)
        if not self._usable(key) or key is None:
            raise ProviderUnavailable(f"{self.provider_name}: not configured")
        if not os.path.exists(audio_path):
            raise ProviderFailed(f"{self.provider_name}: audio file not found")
        return key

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

    @staticmethod
    def _auth_header(key: str) -> str:
        """Return the 'Bearer <key>' auth header value for the key read once for this call."""
        return f"Bearer {key}"
