# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A messaging channel's voice note as a chat turn (#23107), for every channel that receives one.

The audio is fetched by the channel's own authenticated download under a byte cap, its type is judged from its
bytes, and it is recognised by the chosen speech recognition, as in-app voice is. Nothing else takes over when
that cannot run (#24187). The audio is not stored. Neither the audio nor its text is logged here.

At most ``AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX`` notes are downloaded and transcribed at once in one process;
the others wait, and their senders get nothing until their note's turn comes.

Replies are English only, as the channels' other replies are.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from dataclasses import dataclass
from functools import partial
from typing import Any, Awaitable, Callable, Dict, Optional

from autobot_shared.env_registry import env
from autobot_shared.error_boundaries.types import PassThroughError
from autobot_shared.logging_manager import get_logger
from services.channel_media import MediaTooLarge
from services.channel_turn_order import run_in_chat_order

logger = get_logger(__name__)

#: What the agent and the sender are told, in general terms; never an exception's text.
REASONS = {
    "not_configured": "speech recognition is not set up",
    "download": "it could not be downloaded",
    "too_large": "it is larger than the limit for voice notes",
    "too_long": "it is longer than the limit for voice notes",
    "format": "it is not in a supported audio format",
    "engine": "speech recognition did not work",
    "server": "this server could not process it",
    "silence": "no speech was recognised in it",
}
TRANSCRIPT_MARK = "[Voice note, transcribed by speech recognition]"
_WHATSAPP_VOICE_TYPES = frozenset({"audio", "voice"})  # Meta delivers a voice note as "audio"

Fetch = Callable[[int], Awaitable[Optional[bytes]]]
#: This server's engine, ``(audio, mime) -> result``; the route passes it in (``api/channel_recognition.py``).
Recognise = Callable[[bytes, str], Awaitable[dict]]

_slots: Optional[asyncio.Semaphore] = None


def _slot() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(int(env("AUTOBOT_CHANNEL_BACKGROUND_TURNS_MAX")))
    return _slots


class _Unread(Exception):
    """The note was not read; *code* is a key of :data:`REASONS`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class VoiceNoteTurn:
    """The turn's content for the agent, and what the sender is told when the note was not read ("" when it was)."""

    content: str
    notice: str = ""


def _turn(caption: str, body: str, notice: str = "") -> VoiceNoteTurn:
    return VoiceNoteTurn("\n\n".join(part for part in (caption, body) if part), notice)


async def read_voice_note(fetch: Fetch, recognise: Recognise, caption: str = "") -> VoiceNoteTurn:
    """The turn for the voice note *fetch* downloads; *fetch* takes the byte cap."""
    try:
        async with _slot():
            text = await _transcript(fetch, recognise)
    except _Unread as unread:
        reason = REASONS[unread.code]
        cause = type(unread.__cause__).__name__ if unread.__cause__ else "none"
        logger.warning("A channel voice note was not read: %s (cause: %s)", unread.code, cause)
        body = f"[Voice note that could not be read: {reason}. The sender has been told.]"
        return _turn(caption, body, f"I could not read your voice note: {reason}.")
    return _turn(caption, f"{TRANSCRIPT_MARK}\n{text}")


async def _transcript(fetch: Fetch, recognise: Recognise) -> str:
    await _require_configured()  # before anything is downloaded
    audio = await _fetched(fetch)
    mime = _audio_mime(audio)
    await _require_length(audio)
    text = await _recognised(audio, mime, recognise)
    if not text.strip():
        raise _Unread("silence")
    return text


async def _require_configured() -> None:
    from voice_processing import by_choice  # the speech stack is not inert

    try:
        await by_choice.chosen_provider()
    except by_choice.RecognitionRefused as exc:
        raise _Unread("not_configured") from exc
    except Exception as exc:
        raise _Unread("engine") from exc


async def _fetched(fetch: Fetch) -> bytes:
    from media.audio.upload_limits import max_upload_bytes

    try:
        audio = await fetch(max_upload_bytes())
    except MediaTooLarge as exc:
        raise _Unread("too_large") from exc
    except PassThroughError:
        raise  # an unreadable stored credential has its own answer (#17981)
    except Exception as exc:  # a client's error can carry the address, and the address a token: type only
        raise _Unread("download") from exc
    if not audio:
        raise _Unread("download")
    return audio


def _audio_mime(audio: bytes) -> str:
    """The type the bytes are, not the one the channel declares (#17993)."""
    from media.audio.container import ContainerMismatchError, identify_bytes, require_content_matches

    found = identify_bytes(audio)
    try:
        require_content_matches(found, "")
    except ContainerMismatchError as exc:
        raise _Unread("format") from exc
    return "audio/mpeg" if found == ".mp3" else f"audio/{found.lstrip('.')}"


async def _require_length(audio: bytes) -> None:
    if await _decoded_seconds(audio) > float(env("AUTOBOT_CHANNEL_VOICE_NOTE_MAX_SECONDS")):
        raise _Unread("too_long")


async def _decoded_seconds(audio: bytes) -> float:
    """The length of the decoded samples: the sender writes the duration a header states, not these."""
    from autobot_shared.audio_params import STT_SAMPLE_RATE
    from media.audio.decode import UndecodableAudioError, decoded_audio

    try:
        async with decoded_audio(audio) as decoded:
            if isinstance(decoded, str):  # too long to take into memory: a WAV on disk
                return await asyncio.to_thread(_wav_file_seconds, decoded)
            return len(decoded) / STT_SAMPLE_RATE
    except UndecodableAudioError as exc:
        raise _Unread("format" if await asyncio.to_thread(_has_decoder) else "server") from exc
    except Exception as exc:  # a full disk, a stalled or limited decoder
        raise _Unread("server") from exc


def _wav_file_seconds(path: str) -> float:
    from autobot_shared.audio_wav import wav_duration_seconds
    from media.audio.wav_reader import open_wav

    with open_wav(path) as wav:
        return wav_duration_seconds(wav, file_bytes=os.path.getsize(path))


def _has_decoder() -> bool:
    from media.audio.ffmpeg_service import get_ffmpeg_service

    return shutil.which(get_ffmpeg_service().ffmpeg_path) is not None


async def _recognised(audio: bytes, mime: str, recognise: Recognise) -> str:
    """The words, by the chosen recognition, as ``/voice/transcribe`` does it; no language is named (#20113)."""
    from voice_processing import by_choice

    try:
        result = await by_choice.clip_result(audio, "")  # None: this server is chosen
        if result is None:
            result = await recognise(audio, mime)
    except Exception as exc:
        raise _Unread("engine") from exc
    return result.get("text", "")


async def _telegram_audio(file_id: str, declared_size: int, max_bytes: int) -> bytes:
    from services.telegram_bot_service import TelegramBotService

    if declared_size > max_bytes:
        raise MediaTooLarge()
    service = await TelegramBotService.from_redis()
    info = await service.get_file(file_id)
    if (info.get("file_size") or 0) > max_bytes:
        raise MediaTooLarge()
    return await service.download_file(info["file_path"], max_bytes=max_bytes)


async def _whatsapp_audio(media_id: str, max_bytes: int) -> Optional[bytes]:
    from services.whatsapp_service import download_whatsapp_media

    audio, _declared_type = await download_whatsapp_media(media_id, max_bytes=max_bytes)
    return audio


async def telegram_voice_note(unified_message: Any, recognise: Recognise) -> Optional[VoiceNoteTurn]:
    """The turn of a Telegram voice note; None for any other message."""
    metadata = unified_message.metadata
    if metadata.get("file_type") != "voice":
        return None
    fetch = partial(_telegram_audio, metadata.get("file_id"), metadata.get("file_size") or 0)
    return await read_voice_note(fetch, recognise, unified_message.message)


async def whatsapp_voice_note(unified_message: Any, recognise: Recognise) -> Optional[VoiceNoteTurn]:
    """The turn of a WhatsApp voice note; None for any other message."""
    metadata = unified_message.metadata
    if metadata.get("message_type") not in _WHATSAPP_VOICE_TYPES:
        return None
    fetch = partial(_whatsapp_audio, metadata.get("media_id"))
    return await read_voice_note(fetch, recognise, unified_message.message)


def is_whatsapp_voice(raw_message: Dict[str, Any]) -> bool:
    return raw_message.get("message_type") in _WHATSAPP_VOICE_TYPES


async def reply_text(note: Optional[VoiceNoteTurn], answering: Awaitable[Any]) -> str:
    """What is sent back: the agent's answer, behind the notice when the note was not read.

    One message, so the recursion guard counts one send. The sender gets the notice also when the agent fails.
    """
    if note is None or not note.notice:
        return (await answering).content
    try:
        response = await answering
    except Exception as exc:
        logger.error("No answer to a turn with an unread voice note: %s", type(exc).__name__)
        return note.notice
    return f"{note.notice}\n\n{response.content}"


async def telegram_webhook_turn(update: Dict[str, Any], turn: Callable[[], Awaitable[None]]) -> None:
    """One webhook update, in its chat's order; a voice note runs behind the request."""
    from services.telegram_bot_service import TelegramBotService

    message = update.get("message") or {}
    update_id = update.get("update_id")
    await run_in_chat_order(
        f"telegram:{message.get('chat', {}).get('id', '')}",
        turn,
        slow="voice" in message,
        claim="" if update_id is None else f"telegram:{update_id}",
        # Before a 200: an unreadable token stays a 503 that Telegram retries (#17981).
        check=TelegramBotService.from_redis,
    )


async def whatsapp_webhook_turn(raw_message: Dict[str, Any], turn: Callable[[], Awaitable[None]]) -> None:
    """One webhook message, in its chat's order; a voice note runs behind the request."""
    from services.whatsapp_service import build_integration

    message_id = raw_message.get("id")
    await run_in_chat_order(
        f"whatsapp:{raw_message.get('chat_id', '')}",
        turn,
        slow=is_whatsapp_voice(raw_message),
        claim=f"whatsapp:{message_id}" if message_id else "",
        check=build_integration,  # before a 200: an unreadable token stays a 503 that Meta retries (#17981)
    )
