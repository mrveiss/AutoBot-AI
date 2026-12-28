# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place speech AutoBot synthesizes is marked as synthetic (#23316).

Every synthesis route (``/voice/speak``, ``/voice/synthesize``, ``/voice/clone-voice`` and the voice WebSocket's
``tts_start`` event) marks its output through :func:`mark_synthetic`, so a listener's player, a recording or a
downstream system can tell generated speech from a person's. A header is lost once the audio is saved, so every WAV
a synthesis route returns also says it inside the file, through :func:`mark_wav_synthetic` (#23396).
"""

from __future__ import annotations

import struct
from collections.abc import MutableMapping

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The marker's name: an HTTP response header, and the same key on a WebSocket event.
SYNTHETIC_AUDIO_HEADER = "X-Synthetic-Audio"
#: The marker's value: the audio was generated, not recorded.
SYNTHETIC_AUDIO_VALUE = "ai-generated"

_COMMENT = f"{SYNTHETIC_AUDIO_HEADER}: {SYNTHETIC_AUDIO_VALUE}".encode("ascii") + b"\0"
_INFO = b"INFO" + b"ICMT" + struct.pack("<I", len(_COMMENT)) + _COMMENT + b"\0" * (len(_COMMENT) % 2)
#: The ``LIST``/``INFO`` chunk appended to a WAV: the marker as its comment (``ICMT``).
_MARKER_CHUNK = b"LIST" + struct.pack("<I", len(_INFO)) + _INFO


def mark_synthetic(target: MutableMapping[str, str]) -> MutableMapping[str, str]:
    """Mark *target* (a response's ``headers``, or a WebSocket event dict) as carrying synthetic speech."""
    target[SYNTHETIC_AUDIO_HEADER] = SYNTHETIC_AUDIO_VALUE
    return target


def mark_wav_synthetic(data: bytes) -> bytes:
    """*data*, a whole WAV file, with the marker in its container metadata; the audio itself is not touched.

    Bytes that are not a RIFF/WAVE file, or whose declared size is not their own, come back unchanged: appending to
    them would place the chunk where no reader looks.
    """
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    declared = struct.unpack_from("<I", data, 4)[0]
    if declared != len(data) - 8:
        logger.warning("Synthetic marker not written: WAV declares %d bytes and has %d", declared, len(data) - 8)
        return data
    body = data[8:] + b"\0" * (len(data) % 2) + _MARKER_CHUNK
    return b"RIFF" + struct.pack("<I", len(body)) + body
