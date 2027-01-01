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

#: The marker's name: an HTTP response header, and the same key on a WebSocket event.
SYNTHETIC_AUDIO_HEADER = "X-Synthetic-Audio"
#: The marker's value: the audio was generated, not recorded.
SYNTHETIC_AUDIO_VALUE = "ai-generated"

_COMMENT = f"{SYNTHETIC_AUDIO_HEADER}: {SYNTHETIC_AUDIO_VALUE}".encode("ascii") + b"\0"
_INFO = b"INFO" + b"ICMT" + struct.pack("<I", len(_COMMENT)) + _COMMENT + b"\0" * (len(_COMMENT) % 2)
#: The ``LIST``/``INFO`` chunk appended to a WAV: the marker as its comment (``ICMT``).
_MARKER_CHUNK = b"LIST" + struct.pack("<I", len(_INFO)) + _INFO
#: The size a writer that could not seek back leaves in place of the real one.
_ALL_ONES = 0xFFFFFFFF


class UnmarkableAudio(Exception):
    """A WAV with audio in it that cannot carry the marker, so it is not sent."""


def mark_synthetic(target: MutableMapping[str, str]) -> MutableMapping[str, str]:
    """Mark *target* (a response's ``headers``, or a WebSocket event dict) as carrying synthetic speech."""
    target[SYNTHETIC_AUDIO_HEADER] = SYNTHETIC_AUDIO_VALUE
    return target


def _starts_chunk(data: bytes, at: int) -> bool:
    """Whether a chunk can begin at *at*: a printable ASCII id and a size that fits the rest of the file."""
    if at + 8 > len(data) or not all(32 <= byte < 127 for byte in data[at : at + 4]):
        return False
    return struct.unpack_from("<I", data, at + 4)[0] <= len(data) - at - 8


def _sized_chunks(data: bytes, declared: int) -> bytes | None:
    """*data*'s chunks with their true sizes; ``None`` when they do not add up to exactly the whole file.

    A ``data`` size left as a streaming placeholder is given the rest of the file, which is complete in memory.
    All ones is one. Zero is one when the file's own size (*declared*) is a placeholder too, or is right and no
    chunk follows, so that all the rest is that chunk's audio.
    """
    streamed, whole = declared in (0, _ALL_ONES), declared == len(data) - 8
    chunks = bytearray(data[12:])
    at = 12
    while at + 8 <= len(data):
        size = struct.unpack_from("<I", data, at + 4)[0]
        rest = len(data) - at - 8
        unsized = size == 0 and (streamed or (whole and not _starts_chunk(data, at + 8)))
        if data[at : at + 4] == b"data" and (size == _ALL_ONES or unsized):
            size = rest
            struct.pack_into("<I", chunks, at - 8, size)
        if size > rest:
            return None
        at += 8 + size
        if at < len(data):
            at += size % 2
    return bytes(chunks) if at == len(data) else None


def mark_wav_synthetic(data: bytes) -> bytes:
    """*data*, a whole WAV file, with the marker in its container metadata; the audio itself is not touched.

    A file size or ``data`` size that is wrong is written correctly when the chunks add up to the file. A WAV that
    holds audio and whose chunks do not add up cannot be marked without risking the audio, so it raises
    :class:`UnmarkableAudio` and is not sent. Bytes that are not a WAV, or hold no audio and no true size, come
    back unchanged.
    """
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    declared = struct.unpack_from("<I", data, 4)[0]
    chunks = _sized_chunks(data, declared)
    has_audio = b"data" in data[12:]
    if chunks is None or not (has_audio or declared == len(data) - 8):
        if has_audio:
            raise UnmarkableAudio(f"a WAV of {len(data)} bytes whose chunks do not add up")
        return data
    body = b"WAVE" + chunks + b"\0" * (len(chunks) % 2) + _MARKER_CHUNK
    return b"RIFF" + struct.pack("<I", len(body)) + body
