# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A request cancelled during the content check does not lose a complete upload (#24185)."""

import asyncio
import fcntl
import gc
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from autobot_shared.eventually import eventually
from media.audio.container import ContainerMismatchError
from transcriber import upload_store
from transcriber.handover_run import part_path


def _is_locked(path: Path) -> bool:
    with open(path, "rb") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


class _Upload:
    """One upload whose content check waits until the test lets it go."""

    def __init__(self, folder: Path, refusal: Exception | None = None) -> None:
        self.dest = folder / "talk.wav"
        self.checking, self.go, self.refusal = threading.Event(), threading.Event(), refusal
        self.insert, self.start = AsyncMock(return_value=7), AsyncMock()
        self.chunks = [b"", b"audio"]

    def check(self, _part: Path) -> None:
        self.checking.set()
        self.go.wait(5)
        if self.refusal:
            raise self.refusal

    async def read(self, _size: int) -> bytes:
        return self.chunks.pop()

    async def cancelled_during_the_check(self) -> None:
        request = asyncio.create_task(
            upload_store.store_upload(
                self.read,
                self.dest,
                self.insert,
                self.start,
                named=AsyncMock(),
                max_bytes=100,
                chunk_bytes=10,
                check=self.check,
            )
        )
        await eventually(self.checking.is_set, watch=request)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    async def shut_down(self) -> None:
        """Let the check end only once the shutdown is already waiting for it."""
        asyncio.get_running_loop().call_soon(self.go.set)
        await upload_store.finish_uploads()


@pytest.mark.asyncio
async def test_an_accepted_file_is_stored_and_started_although_the_request_is_gone(tmp_path):
    upload = _Upload(tmp_path)
    await upload.cancelled_during_the_check()
    part = part_path(upload.dest)
    assert part.exists() and _is_locked(part), "nothing may remove it while it is being judged"

    await upload.shut_down()

    upload.start.assert_awaited_once_with(7)
    assert upload.dest.exists() and not part.exists() and not _is_locked(upload.dest)


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [ContainerMismatchError("no", "WAV", "OGG"), OSError("unreadable")])
async def test_a_file_refused_after_the_request_is_gone_leaves_nothing_and_no_stray_report(tmp_path, refusal):
    reported = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: reported.append(context))
    upload = _Upload(tmp_path, refusal)
    await upload.cancelled_during_the_check()
    assert part_path(upload.dest).exists()

    await upload.shut_down()
    gc.collect()

    assert list(tmp_path.iterdir()) == [] and reported == []
    upload.insert.assert_not_awaited()
    upload.start.assert_not_awaited()
