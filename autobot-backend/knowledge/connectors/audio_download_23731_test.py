# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A media download stops on no progress or a full disk, never on total time (#23731)."""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from autobot_shared import http_client
from knowledge.connectors.audio_connector import _download_direct_url
from knowledge.connectors.base import CONTENT_URL_EGRESS
from media.audio import disk_reserve

_URL = "https://media.example.com/recording.mp3"


def _serve(monkeypatch, blocks: int, *, stalls: bool = False) -> dict:
    """Replace the HTTP client with one that sends *blocks* slowly; returns the request's arguments."""
    seen: dict = {}

    async def body(_size):
        for _ in range(blocks):
            await asyncio.sleep(0.05)
            yield b"x" * 10
        if stalls:
            await asyncio.Event().wait()

    @contextlib.asynccontextmanager
    async def tracked_request(_method, _url, **kwargs):
        seen.update(kwargs)
        yield SimpleNamespace(status=200, content_length=None, content=SimpleNamespace(iter_chunked=body))

    monkeypatch.setattr(http_client, "get_http_client", lambda: SimpleNamespace(tracked_request=tracked_request))
    return seen


@pytest.mark.asyncio
async def test_a_slow_download_that_keeps_arriving_outlives_the_stall_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DOWNLOAD_STALL_SECONDS", "0.5")
    seen = _serve(monkeypatch, blocks=20)  # about a second in all
    path = await _download_direct_url(_URL, str(tmp_path))
    assert (tmp_path / "recording.mp3").stat().st_size == 200 and path.endswith("recording.mp3")
    assert seen["timeout"].total is None
    assert seen["guard_egress"] is CONTENT_URL_EGRESS


@pytest.mark.asyncio
async def test_a_stalled_download_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_DOWNLOAD_STALL_SECONDS", "0.3")
    _serve(monkeypatch, blocks=1, stalls=True)
    with pytest.raises(asyncio.TimeoutError, match="sent nothing"):
        await _download_direct_url(_URL, str(tmp_path))


@pytest.mark.asyncio
async def test_a_download_stops_before_the_disk_reserve_is_used(tmp_path, monkeypatch):
    _serve(monkeypatch, blocks=3)
    monkeypatch.setattr(disk_reserve.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    with pytest.raises(disk_reserve.DiskReserveError, match="kept free"):
        await _download_direct_url(_URL, str(tmp_path))
