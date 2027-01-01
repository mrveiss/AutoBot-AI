# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Screenshots and captured speech are read and written in a thread (#24525)."""

import base64
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import voice_interface
from api import vnc_manager, vnc_mcp


@pytest.fixture()
def file_threads(monkeypatch):
    """The thread of every whole-file read or write made through ``Path``."""
    threads: list[int] = []
    real_read, real_write = Path.read_bytes, Path.write_bytes

    def _read(path):
        threads.append(threading.get_ident())
        return real_read(path)

    def _write(path, data):
        threads.append(threading.get_ident())
        return real_write(path, data)

    monkeypatch.setattr(Path, "read_bytes", _read)
    monkeypatch.setattr(Path, "write_bytes", _write)
    return threads


@pytest.mark.asyncio
async def test_the_desktop_screenshot_is_read_off_the_loop(monkeypatch, file_threads):
    async def _capture(path: str) -> bool:
        with open(path, "wb") as fh:  # noqa: ASYNC_BLOCKING_IO -- the stand-in's own setup
            fh.write(b"png")
        return True

    monkeypatch.setattr(vnc_mcp, "_capture_desktop_png", _capture)

    result = await vnc_mcp.desktop_screenshot_mcp()

    assert base64.b64decode(result["image_data"]) == b"png"
    assert file_threads and threading.get_ident() not in file_threads


@pytest.mark.asyncio
async def test_a_session_screenshot_is_written_off_the_loop(monkeypatch, file_threads):
    shot = {"status": "success", "image_data": base64.b64encode(b"png").decode()}
    monkeypatch.setattr(vnc_manager, "vnc_screenshot", AsyncMock(return_value=shot))

    result = await vnc_manager.save_session_screenshot(session_id="s24525", host_id="h", admin_check=True)

    assert result["status"] == "success"
    assert file_threads and threading.get_ident() not in file_threads


@pytest.mark.asyncio
async def test_captured_speech_is_written_off_the_loop(monkeypatch, file_threads):
    engine = voice_interface.VoiceInterface.__new__(voice_interface.VoiceInterface)
    monkeypatch.setattr(engine, "_transcribe_with_registry", AsyncMock(return_value="hi"))

    assert (await engine._recognize(b"wav"))["text"] == "hi"
    assert file_threads and threading.get_ident() not in file_threads
