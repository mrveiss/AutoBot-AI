# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading the TTS worker's stream body: ``[4-byte length][WAV]`` frames, then a terminal frame (#12501, #23372).

The worker side is ``_framed_stream`` in ``tts-worker.py.j2``; the constants here must match it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import aiohttp

#: The worker's stream terminal frames (#23372); must match ``tts-worker.py.j2``. A worker that sends them says so
#: with this response header; one that predates them ends its stream at EOF, which this client still accepts.
STREAM_END_MARKER_HEADER = "X-TTS-Stream-End"
STREAM_ERROR_LENGTH = 0xFFFFFFFF
#: The longest error code read off the wire; the worker's codes are a few bytes, so a longer one is a corrupt frame.
STREAM_ERROR_CODE_MAX_BYTES = 256


class TTSStreamFailed(RuntimeError):
    """A stream the worker had started could not finish (#23372); ``code`` is the worker's, when it sent one.

    Deliberately not ``TTSWorkerUnavailable``: the 200 and some audio may already have gone out, so answering it
    with another voice would repeat the reply, and ``voice.not_found`` is the request's fault, not the worker's.
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(f"{message} ({code})" if code else message)
        self.code = code


async def _read_stream_error(content: aiohttp.StreamReader) -> TTSStreamFailed:
    """The failure an error frame carries: ``[4-byte length][UTF-8 code]`` after its header."""
    try:
        size = int.from_bytes(await content.readexactly(4), "big")
        if size > STREAM_ERROR_CODE_MAX_BYTES:
            return TTSStreamFailed("TTS stream failed; its error frame was malformed")
        code = (await content.readexactly(size)).decode("utf-8", errors="replace")
    except asyncio.IncompleteReadError:
        return TTSStreamFailed("TTS stream failed; its error frame was cut off")
    return TTSStreamFailed("TTS stream failed on the worker", code=code)


async def read_stream_frames(content: aiohttp.StreamReader, marked: bool) -> AsyncIterator[bytes]:
    """Yield each WAV frame; with ``marked``, end only at the end frame and raise on anything else (#23372)."""
    while True:
        try:
            header = await content.readexactly(4)
        except asyncio.IncompleteReadError as e:
            if marked:
                raise TTSStreamFailed("TTS stream ended without its end frame") from e
            return  # a worker that predates the end frame ends at EOF
        chunk_len = int.from_bytes(header, "big")
        if marked and chunk_len == 0:
            return
        if marked and chunk_len == STREAM_ERROR_LENGTH:
            raise await _read_stream_error(content)
        try:
            yield await content.readexactly(chunk_len)
        except asyncio.IncompleteReadError as e:
            raise RuntimeError("TTS stream truncated mid-chunk") from e
