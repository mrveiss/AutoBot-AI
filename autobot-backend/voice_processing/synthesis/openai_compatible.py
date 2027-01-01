# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speech output by the OpenAI-compatible speech server an administrator names, ``POST {base}/v1/audio/speech``
(#23066): EXTERNAL, even on this host.

Address, model, voices and languages: ``voice_processing/speech_output_server.py``, set on the SLM. Vault
credential, optional: OPENAI_COMPATIBLE_TTS_API_KEY. The text is sent only while a saved choice names this
provider, asked again right before each body goes. Which addresses are allowed is ``speech_server.py``'s. The
server's answers are never logged or passed on: they may quote the key or the text.

The request names no language; the server reads the text in the language it is written in.
"""

import asyncio
import contextlib
import io
import struct
import wave
from collections.abc import AsyncIterator
from functools import partial
from typing import Any

import aiohttp

from autobot_shared.env_registry import env
from autobot_shared.http_client import get_http_client
from autobot_shared.http_client_manager import checked_before_send
from autobot_shared.http_egress_guard import EGRESS_POLICY, EgressBlockedError
from autobot_shared.logging_manager import get_logger
from services import speech_output, speech_usage
from services.synthetic_audio import UnmarkableAudio, mark_wav_synthetic
from services.tts_client import TTSWorkerUnavailable
from voice_processing import speech_output_server, speech_server
from voice_processing.providers.cloud.base import vault_key
from voice_processing.synthesis import OPENAI_COMPATIBLE_PROVIDER_ID, SynthesisProvider

logger = get_logger(__name__)

_KEY_NAME = "OPENAI_COMPATIBLE_TTS_API_KEY"  # pragma: allowlist secret


def _refused(reason: str) -> TTSWorkerUnavailable:
    """Log *reason*, which holds neither the key nor the text, and give the error to raise."""
    logger.warning("The speech server was not used or did not answer: %s", reason)
    return TTSWorkerUnavailable(reason)


def _still_chosen(server: speech_output_server.SpeechOutputServer) -> None:
    """Raise unless the saved choice still names this provider and the saved server is still *server*, the one
    about to be sent to (#18233). BLOCKING file reads."""
    from voice_processing.synthesis.selection import speech_output_choice  # function-local: it names this module's id

    chosen = speech_output_choice()
    if chosen is None:
        raise speech_output.SpeechOutputNotConfigured(speech_output.SPEECH_NOT_CONFIGURED_MESSAGE)
    if chosen != OPENAI_COMPATIBLE_PROVIDER_ID:
        raise _refused("it is no longer the chosen provider; no text was sent")
    if speech_output_server.read_output_server() != server:
        raise _refused("its server was changed; no text was sent")


def _prepared(text: str, language: str) -> str:
    """*text* as one request may hold it: the callers that skip ``speech_output`` get its limit and shaping here."""
    if len(text) > speech_output.MAX_TEXT_CHARS:
        raise _refused(speech_output.text_too_long_message())
    spoken = speech_output.spoken_text(text, language)
    if not spoken:
        raise _refused("the text holds nothing to say")
    return spoken


def _as_wav(audio: bytes) -> bytes:
    """*audio* as a PCM WAV with true sizes; a server that streams its header leaves placeholders there.

    Anything else is refused: audio that is no WAV could not be marked as synthetic.
    """
    with contextlib.suppress(UnmarkableAudio):  # what it cannot size is judged below as it came
        audio = mark_wav_synthetic(audio)  # gives placeholder sizes, all ones or zero, their true values
    buffer = io.BytesIO()
    try:
        with wave.open(io.BytesIO(audio), "rb") as source:
            params = source.getparams()
            frames = source.readframes(source.getnframes())
        frames = frames[: len(frames) - len(frames) % (params.nchannels * params.sampwidth)]
        if frames:
            with wave.open(buffer, "wb") as out:
                out.setnchannels(params.nchannels)
                out.setsampwidth(params.sampwidth)
                out.setframerate(params.framerate)
                out.writeframes(frames)
    except (wave.Error, EOFError, RuntimeError, struct.error):  # a broken header or chunk, in or out
        raise _refused("its answer is not a PCM WAV") from None
    if not frames:
        raise _refused("its answer holds no audio")
    return buffer.getvalue()


async def _read_answer(response: aiohttp.ClientResponse) -> bytes:
    """The audio of a 200 answer, bounded; anything else is the typed failure."""
    if response.status != 200:
        raise _refused(f"it answered {response.status}")
    audio = await speech_server.read_bounded(response, int(env("AUTOBOT_TTS_SERVER_ANSWER_MAX_BYTES")))
    if audio is None:
        raise _refused("its answer is above the size limit")
    return audio


def _timeout() -> aiohttp.ClientTimeout:
    """The limit of one request; connecting has its own, so a silent address leaves time for the next."""
    return aiohttp.ClientTimeout(
        total=env("AUTOBOT_TTS_SERVER_TIMEOUT_SECONDS"), connect=env("AUTOBOT_TTS_SERVER_CONNECT_TIMEOUT_SECONDS")
    )


def _confirm_send(server: speech_output_server.SpeechOutputServer) -> None:
    """The last check before a body leaves; passing it counts one request (#24516). BLOCKING."""
    _still_chosen(server)
    speech_usage.sent()


async def _post(server: speech_output_server.SpeechOutputServer, body: dict, key: str | None) -> bytes:
    """One request through the shared client under the egress policy; no redirect is followed."""

    async def attempt(url: str, arguments: dict) -> bytes:
        async with get_http_client().tracked_request(
            "POST",
            url,
            json=body,
            timeout=_timeout(),
            guard_egress=EGRESS_POLICY,  # a server-chosen address: an administrator's setting
            **arguments,
        ) as response:
            return await _read_answer(response)

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        checked = await speech_server.checked_server(server.base_url)
        if checked is None:
            raise _refused("the address is not on this host or a private network, so it needs https")
        with checked_before_send(partial(_confirm_send, server)):
            return await speech_server.at_checked_addresses(checked, "/v1/audio/speech", headers, attempt)
    except EgressBlockedError:
        raise _refused("the address is not allowed") from None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        raise _refused(f"the request failed ({type(exc).__name__})") from None


class OpenAICompatibleSynthesis(SynthesisProvider):
    """The named speech server. It keeps and clones no voice."""

    provider_id = OPENAI_COMPATIBLE_PROVIDER_ID
    is_external = True
    takes_personality_voices = False
    voices_are_editable = True

    @property
    def supported_languages(self) -> list[str]:
        """The saved ones, none while nothing is set up. BLOCKING file read."""
        server = speech_output_server.read_output_server()
        return list(server.languages) if server else []

    def configured(self) -> bool:
        return speech_output_server.read_output_server() is not None

    async def is_available(self) -> bool:
        return await asyncio.to_thread(self.configured)

    async def _server(self) -> speech_output_server.SpeechOutputServer:
        server = await asyncio.to_thread(speech_output_server.read_output_server)
        if server is None:
            raise _refused("no speech server is set up")
        return server

    async def synthesize(self, text: str, voice_id: str = "", language: str = "") -> bytes:
        server = await self._server()
        body = {
            "model": server.model_id,
            "voice": voice_id if voice_id in server.voices else server.default_voice,
            "input": _prepared(text, language),
            "response_format": "wav",
        }
        key = await asyncio.to_thread(vault_key, _KEY_NAME, type(self).__name__)
        call = speech_usage.SpeechCall(
            speech_usage.OUTPUT, "OpenAI-compatible speech server", server.model_id, characters=len(body["input"])
        )
        with speech_usage.metered(call):
            return _as_wav(await _post(server, body, key))

    async def stream_or_synthesize(self, text: str, voice_id: str = "", language: str = "") -> AsyncIterator[bytes]:
        yield await self.synthesize(text, voice_id=voice_id, language=language)

    async def list_voices(self) -> list[dict]:
        server = await asyncio.to_thread(speech_output_server.read_output_server)
        return [{"id": name, "name": name, "builtin": True} for name in server.voices] if server else []

    async def clone_voice(self, text: str, reference_audio: bytes) -> bytes:
        raise speech_output.SpeechProviderCannot(speech_output.PROVIDER_CANNOT_MESSAGE)

    async def create_voice(self, name: str, audio_bytes: bytes, *args: Any, **kwargs: Any) -> dict:
        raise speech_output.SpeechProviderCannot(speech_output.PROVIDER_CANNOT_MESSAGE)

    async def delete_voice(self, voice_id: str) -> bool:
        raise speech_output.SpeechProviderCannot(speech_output.PROVIDER_CANNOT_MESSAGE)
