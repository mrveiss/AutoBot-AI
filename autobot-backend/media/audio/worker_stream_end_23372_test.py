# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker stream ends with a terminal frame, and the backend reads it, so a failed render is never silence (#23372).

The worker's own code runs, loaded out of ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363); its bytes
are read by the backend's own ``read_stream_frames``. Only the render is faked.
"""

from __future__ import annotations

import asyncio
import logging
import types

import pytest

from services import tts_stream_framing
from services.tts_stream_framing import TTSStreamFailed, read_stream_frames
from testkit.tts_worker_template import load_tts_worker_template

_CHUNKS = [b"RIFF-one", b"RIFF-two"]


class _Bytes:
    """``aiohttp.StreamReader.readexactly`` over the bytes the worker produced."""

    def __init__(self, data: bytes) -> None:
        self._data, self._pos = data, 0

    async def readexactly(self, n: int) -> bytes:
        chunk = self._data[self._pos : self._pos + n]
        self._pos += len(chunk)
        if len(chunk) < n:
            raise asyncio.IncompleteReadError(chunk, n)
        return chunk


def _render(chunks, error: Exception | None = None):
    async def _stream_synthesis_async(_text, _voice_id):
        for chunk in chunks:
            yield chunk
        if error is not None:
            raise error

    return _stream_synthesis_async


def _worker(render) -> dict:
    return load_tts_worker_template(
        {"_framed_stream", "STREAM_END_MARKER_HEADER", "STREAM_ERROR_LENGTH"},
        provide={"_stream_synthesis_async": render, "logger": logging.getLogger("tts-worker-test")},
    )


async def _wire(render) -> bytes:
    return b"".join([frame async for frame in _worker(render)["_framed_stream"]("hi", "alba")])


async def _read(data: bytes, marked: bool = True) -> list[bytes]:
    return [chunk async for chunk in read_stream_frames(_Bytes(data), marked)]


@pytest.mark.asyncio
async def test_a_complete_stream_ends_with_the_end_frame_and_reads_back_whole():
    data = await _wire(_render(_CHUNKS))
    assert data.endswith((0).to_bytes(4, "big"))
    assert await _read(data) == _CHUNKS


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [[], _CHUNKS], ids=["before-any-frame", "between-frames"])
@pytest.mark.parametrize(
    ("error", "code"),
    [(ValueError("Voice profile not found: x"), "voice.not_found"), (RuntimeError("model"), "synthesis.failed")],
)
async def test_a_render_that_fails_raises_on_the_backend_with_the_workers_code(before, error, code):
    data = await _wire(_render(before, error))
    received: list[bytes] = []
    with pytest.raises(TTSStreamFailed) as caught:
        async for chunk in read_stream_frames(_Bytes(data), True):
            received.append(chunk)
    assert caught.value.code == code
    assert received == before  # the audio before the failure still played


@pytest.mark.asyncio
async def test_a_marked_stream_cut_on_a_frame_boundary_raises_instead_of_ending():
    data = await _wire(_render(_CHUNKS))
    with pytest.raises(TTSStreamFailed, match="without its end frame"):
        await _read(data[:-4])  # every frame intact, the end frame lost


@pytest.mark.asyncio
async def test_a_corrupt_error_frame_is_refused_without_reading_its_claimed_length():
    corrupt = tts_stream_framing.STREAM_ERROR_LENGTH.to_bytes(4, "big") + (2**31).to_bytes(4, "big")
    with pytest.raises(TTSStreamFailed, match="malformed"):
        await _read(corrupt)


@pytest.mark.asyncio
async def test_a_stream_from_a_worker_without_the_end_frame_still_ends_at_eof():
    legacy = b"".join(len(c).to_bytes(4, "big") + c for c in _CHUNKS)
    assert await _read(legacy, marked=False) == _CHUNKS


def test_the_worker_and_the_backend_agree_on_the_wire():
    ns = _worker(_render([]))
    assert ns["STREAM_END_MARKER_HEADER"] == tts_stream_framing.STREAM_END_MARKER_HEADER
    assert ns["STREAM_ERROR_LENGTH"] == tts_stream_framing.STREAM_ERROR_LENGTH


def test_the_stream_route_announces_the_end_frame():
    def _resolve_leased(_voice_id):
        return None

    ns = load_tts_worker_template(
        {"synthesize_stream"},
        provide={
            "app": types.SimpleNamespace(post=lambda *_a, **_k: (lambda handler: handler)),
            "_model_loaded": True,
            "_resolve_leased": _resolve_leased,
            "_stream_synthesis_async": _render(_CHUNKS),
            "logger": logging.getLogger("tts-worker-test"),
        },
    )
    response = asyncio.run(ns["synthesize_stream"](text="hi", voice_id="alba"))
    assert response.headers.get(tts_stream_framing.STREAM_END_MARKER_HEADER) == "1"
