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
from unittest.mock import patch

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
    async def _stream_synthesis_async(_text, _voice_id, _rate):
        for chunk in chunks:
            yield chunk
        if error is not None:
            raise error

    return _stream_synthesis_async


def _worker(render) -> dict:
    return load_tts_worker_template(
        {"_framed_stream", "STREAM_END_MARKER_HEADER", "STREAM_ERROR_LENGTH", "VoiceNotFound"},
        provide={"_stream_synthesis_async": render, "logger": logging.getLogger("tts-worker-test")},
    )


async def _wire(render, terminal: bool = True) -> bytes:
    return b"".join([frame async for frame in _worker(render)["_framed_stream"]("hi", "alba", terminal)])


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
    [
        # The worker's own class, from the namespace that runs the stream: a second load defines a second class.
        (lambda ns: ns["VoiceNotFound"]("Voice profile not found: x"), "voice.not_found"),
        (lambda ns: RuntimeError("model"), "synthesis.failed"),
        (lambda ns: ValueError("math domain error"), "synthesis.failed"),  # not the lookup, so not a 404
    ],
    ids=["voice-not-found", "runtime-error", "other-value-error"],
)
async def test_a_render_that_fails_raises_on_the_backend_with_the_workers_code(before, error, code):
    ns: dict = {}

    async def render(_text, _voice_id, _rate):
        for chunk in before:
            yield chunk
        raise error(ns)

    ns.update(_worker(render))
    data = b"".join([frame async for frame in ns["_framed_stream"]("hi", "alba", True)])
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
async def test_a_frame_longer_than_the_cap_is_refused_before_it_is_read():
    oversized = (tts_stream_framing.STREAM_FRAME_MAX_BYTES + 1).to_bytes(4, "big")
    for marked in (True, False):
        with pytest.raises(TTSStreamFailed, match="exceeds"):
            await _read(oversized, marked=marked)


@pytest.mark.asyncio
@pytest.mark.parametrize("marked", [True, False], ids=["marked", "legacy"])
async def test_a_header_cut_partway_is_reported_as_a_cut_header(marked):
    data = await _wire(_render(_CHUNKS))
    whole_frames = len(data) - 4  # every WAV frame, without the end frame
    with pytest.raises(TTSStreamFailed, match="mid-header after 2 of 4 bytes"):
        await _read(data[: whole_frames + 2], marked=marked)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [None, RuntimeError("model")], ids=["complete", "failed"])
async def test_a_backend_that_did_not_ask_gets_the_old_body(error):
    """An older backend reads no terminal frame: the body is the WAV frames alone, as before #23372."""
    data = await _wire(_render(_CHUNKS, error), terminal=False)
    assert data == b"".join(len(c).to_bytes(4, "big") + c for c in _CHUNKS)


@pytest.mark.asyncio
async def test_a_stream_from_a_worker_without_the_end_frame_still_ends_at_eof():
    legacy = b"".join(len(c).to_bytes(4, "big") + c for c in _CHUNKS)
    assert await _read(legacy, marked=False) == _CHUNKS


def test_the_worker_and_the_backend_agree_on_the_wire():
    ns = _worker(_render([]))
    assert ns["STREAM_END_MARKER_HEADER"] == tts_stream_framing.STREAM_END_MARKER_HEADER
    assert ns["STREAM_ERROR_LENGTH"] == tts_stream_framing.STREAM_ERROR_LENGTH


@pytest.mark.parametrize(("asked", "announced"), [("1", "1"), ("", None)], ids=["asked", "not-asked"])
def test_the_stream_route_sends_terminal_frames_only_when_asked(asked, announced):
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
    response = asyncio.run(ns["synthesize_stream"](text="hi", voice_id="alba", stream_end=asked))
    assert response.headers.get(tts_stream_framing.STREAM_END_MARKER_HEADER) == announced


@pytest.mark.asyncio
async def test_the_http_stream_route_aborts_on_a_failed_stream_rather_than_ending_clean():
    """Past the 200 the failure aborts the chunked body; a clean end here would play a cut reply as complete."""
    from api.voice_synthesis import _framed_audio_chunks

    async def stream_or_synthesize(_text, **_kwargs):
        yield _CHUNKS[0]
        raise TTSStreamFailed("TTS stream failed on the worker", code="synthesis.failed")

    provider = types.SimpleNamespace(stream_or_synthesize=stream_or_synthesize)
    received: list[bytes] = []
    with patch("services.speech_output.resolve_tts_provider", return_value=provider), pytest.raises(TTSStreamFailed):
        async for framed in _framed_audio_chunks("hi", "alba", "en"):
            received.append(framed)
    assert received == [len(_CHUNKS[0]).to_bytes(4, "big") + _CHUNKS[0]]
