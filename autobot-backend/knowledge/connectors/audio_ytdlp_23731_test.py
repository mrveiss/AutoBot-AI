# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A yt-dlp download runs off the event loop and stops for a full disk or a cancelled caller (#23731)."""

import asyncio
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from knowledge.connectors.audio_connector import _download_audio_yt_dlp, _extract_yt_metadata
from media.audio import disk_reserve

_URL = "https://media.example.com/watch"


class _FakeYoutubeDL:
    """Calls the progress hooks block after block until *finish* is set or one of them raises."""

    def __init__(self, options: dict, state: SimpleNamespace):
        self._options, self._state = options, state

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def extract_info(self, _url, download):
        state = self._state
        state.options = self._options
        state.started.set()
        try:
            for _ in range(500):  # bounded: a test that goes wrong ends instead of hanging
                for hook in self._options["progress_hooks"]:
                    hook({"status": "downloading"})
                if state.finish.wait(0.01):
                    break
            with open(self._options["outtmpl"] % {"id": "clip", "ext": "webm"}, "wb") as fh:
                fh.write(b"audio")
        finally:
            state.ended.set()
        return {"id": "clip"}


@pytest.fixture
def yt_dlp(monkeypatch):
    state = SimpleNamespace(started=threading.Event(), finish=threading.Event(), ended=threading.Event())
    module = SimpleNamespace(YoutubeDL=lambda options: _FakeYoutubeDL(options, state))
    monkeypatch.setitem(sys.modules, "yt_dlp", module)
    return state


@pytest.mark.asyncio
async def test_the_loop_stays_free_while_yt_dlp_downloads(tmp_path, yt_dlp):
    async def release_from_the_loop():
        await asyncio.to_thread(yt_dlp.started.wait, 5)
        assert not yt_dlp.ended.is_set(), "the download held the event loop until it ended"
        yt_dlp.finish.set()

    path, _ = await asyncio.gather(_download_audio_yt_dlp(_URL, str(tmp_path)), release_from_the_loop())

    assert os.path.basename(path) == "clip.webm"
    assert yt_dlp.options["socket_timeout"] > 0 and "postprocessors" not in yt_dlp.options
    assert yt_dlp.options["noplaylist"] is True


def test_the_title_is_looked_up_for_the_one_video_too(yt_dlp):
    yt_dlp.finish.set()
    _extract_yt_metadata(_URL)
    assert yt_dlp.options["noplaylist"] is True


@pytest.mark.asyncio
async def test_a_full_disk_stops_yt_dlp(tmp_path, yt_dlp, monkeypatch):
    monkeypatch.setattr(disk_reserve.shutil, "disk_usage", lambda _path: SimpleNamespace(free=0))
    with pytest.raises(disk_reserve.DiskReserveError):
        await _download_audio_yt_dlp(_URL, str(tmp_path))
    assert not os.listdir(tmp_path)


@pytest.mark.asyncio
async def test_a_cancelled_caller_stops_yt_dlp(tmp_path, yt_dlp):
    download = asyncio.ensure_future(_download_audio_yt_dlp(_URL, str(tmp_path)))
    await asyncio.to_thread(yt_dlp.started.wait, 5)
    download.cancel()
    with pytest.raises(asyncio.CancelledError):
        await download
    assert yt_dlp.ended.is_set(), "the thread was left running"
    assert not os.listdir(tmp_path)


@pytest.mark.asyncio
async def test_a_broadcast_that_is_still_running_is_refused_and_a_finished_one_is_not(tmp_path, yt_dlp):
    yt_dlp.finish.set()
    await _download_audio_yt_dlp(_URL, str(tmp_path))
    refuse = yt_dlp.options["match_filter"]
    assert refuse({"id": "clip", "is_live": False}, incomplete=False) is None
    with pytest.raises(RuntimeError, match="live broadcast"):
        refuse({"id": "clip", "is_live": True}, incomplete=True)
