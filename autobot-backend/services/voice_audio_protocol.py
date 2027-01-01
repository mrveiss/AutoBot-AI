# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The wire format of the live audio channel, ``/api/voice/stream/audio`` (#22986).

Audio is sent as binary messages: raw PCM, signed 16-bit little-endian, mono, 16 000 Hz, no header per frame.
Everything else is a JSON text message.

Page to server:
    {"type": "start", "sample_rate": 16000, "encoding": "pcm_s16le", "channels": 1,
     "language": "", "language_hint": "", "previous_language": "", "silence_ms": 800}   - first, once
    {"type": "config", ...}   - any of silence_ms, language, language_hint, previous_language
    {"type": "stop"}          - end the utterance in hand now
    {"type": "reset"}         - drop the utterance in hand
    {"type": "ping"}

Server to page:
    {"type": "ready", "max_frame_bytes": n, "max_utterance_seconds": n, "partials": bool}  - audio may be sent
    {"type": "speech_start", "utterance": n}
    {"type": "speech_cancel", "utterance": n}          - too short, or reset
    {"type": "speech_end", "utterance": n, "cut": bool} - cut: the length cap ended it
    {"type": "final", "utterance": n, "text": "...", "language": "...", "confidence": 0.9, "pending": n}
                          - with the turn_language fields of POST /transcribe; pending: utterances still waiting
    {"type": "error", "code": "...", "utterance": n, "pending": n}   - codes only, never an error's own text
    {"type": "pong"}

The channel asks the same right as the voice routes. Close codes: 4001 no sign-in, 4003 no voice right,
4009 recognition cannot run here, 4029 too many sessions, 1008 a message against this format, 1013 server busy,
1011 it failed, 1000 idle or the longest session. A session that loses its sign-in or right while open is sent
``voice.authentication_required`` or ``voice.permission_required`` before the close; a connection refused at the
start is only closed.
"""

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

from fastapi import WebSocket
from starlette.websockets import WebSocketState

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

ENCODING = "pcm_s16le"
MAX_CONTROL_CHARS = env("AUTOBOT_VOICE_INGEST_MAX_CONTROL_CHARS")
#: A language as a page names it (``lv``, ``lv-LV``); it reaches the recogniser and the log.
_LANGUAGE = re.compile(r"[A-Za-z0-9_-]{0,35}")
_LANGUAGE_FIELDS = {"language": "language", "language_hint": "hint", "previous_language": "previous"}


@dataclass(frozen=True)
class ChannelEnding:
    """Why the server closes a channel: the code the page is told, if any, and the close code."""

    code: str
    close: int


BAD_FRAME = ChannelEnding("voice.bad_frame", 1008)
TOO_FAST = ChannelEnding("voice.audio_too_fast", 1008)
SESSION_ENDED = ChannelEnding("voice.session_ended", 1000)
IDLE = ChannelEnding("", 1000)
TOO_MANY = ChannelEnding("voice.too_many_sessions", 4029)
BUSY = ChannelEnding("voice.server_busy", 1013)
UNAVAILABLE = ChannelEnding("voice.unavailable", 1011)
NO_DETECTOR = ChannelEnding("voice.speech_detection_unavailable", 4009)
#: A session whose caller may no longer be served, by the close code the route's check answers with.
WITHDRAWN = {
    4001: ChannelEnding("voice.authentication_required", 4001),
    4003: ChannelEnding("voice.permission_required", 4003),
}


@dataclass
class StreamSettings:
    """What the page said about its audio; ``silence_ms`` None means the default."""

    language: str = ""
    hint: str = ""
    previous: str = ""
    silence_ms: Optional[int] = None

    def update(self, message: dict) -> bool:
        """Take the fields *message* carries; False, with nothing taken, when one of them is not valid."""
        changed: dict[str, Any] = {}
        for wire, name in _LANGUAGE_FIELDS.items():
            if wire in message:
                value = message[wire] or ""
                if not isinstance(value, str) or not _LANGUAGE.fullmatch(value):
                    return False
                changed[name] = value
        if "silence_ms" in message:
            value = message["silence_ms"]
            if value is not None and type(value) is not int:
                return False
            changed["silence_ms"] = value
        self.__dict__.update(changed)
        return True


def parse_control(text: Optional[str]) -> Optional[dict]:
    """The JSON message in *text*; None for anything that is not one."""
    if text is None or len(text) > MAX_CONTROL_CHARS:
        return None
    try:
        message = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return message if isinstance(message, dict) and isinstance(message.get("type"), str) else None


def parse_start(message: Optional[dict]) -> Optional[StreamSettings]:
    """The settings of a valid ``start``; None for any other message."""
    if not message or message["type"] != "start":
        return None
    audio = (message.get("sample_rate"), message.get("encoding"), message.get("channels"))
    if audio != (STT_SAMPLE_RATE, ENCODING, 1):
        return None
    settings = StreamSettings()
    return settings if settings.update(message) else None


class AudioChannel:
    """The sending side: one message at a time, and nothing once the socket has gone."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        self._lock = asyncio.Lock()

    async def send(self, payload: dict, still: Optional[Callable[[], bool]] = None) -> None:
        """Send *payload*; with *still*, only if it is true when the message's turn comes."""
        async with self._lock:
            if (still and not still()) or self._websocket.client_state != WebSocketState.CONNECTED:
                return
            try:
                await self._websocket.send_json(payload)
            except Exception as exc:  # noqa: BLE001 - the receive loop notices a gone page
                logger.debug("A message of the live audio channel was not sent: %s", type(exc).__name__)

    async def error(self, code: str, **fields: Any) -> None:
        await self.send({"type": "error", "code": code, **fields})

    async def end(self, ending: ChannelEnding) -> None:
        """Say why, and close."""
        if ending.code:
            await self.error(ending.code)
        try:
            await self._websocket.close(code=ending.close, reason=ending.code)
        except Exception as exc:  # noqa: BLE001 - already closed
            logger.debug("The live audio channel was already closed: %s", type(exc).__name__)
