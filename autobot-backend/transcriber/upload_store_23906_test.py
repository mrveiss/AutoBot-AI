# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23906: a shutdown that cancels an upload during its insert removes the file only when no row names it."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from initialization import lifespan_shutdown
from media.audio.container import ContainerMismatchError
from transcriber import handover_run, upload_store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("named", "kept"),
    [
        (AsyncMock(return_value=True), True),
        (AsyncMock(return_value=False), False),
        (AsyncMock(side_effect=RuntimeError("database closed")), True),
    ],
    ids=["row committed", "no row", "cannot be told"],
)
async def test_a_cancelled_insert_keeps_the_file_unless_surely_unnamed(tmp_path, named, kept):
    part, dest = tmp_path / ".a.part", tmp_path / "a.wav"
    await asyncio.to_thread(part.write_bytes, b"audio")
    reached = asyncio.Event()

    async def insert(_path):
        reached.set()
        await asyncio.Event().wait()

    start = AsyncMock()
    keeping = asyncio.ensure_future(upload_store._keep(part, dest, insert, start, named))
    await asyncio.wait_for(reached.wait(), 5)
    keeping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await keeping

    assert dest.exists() is kept and not part.exists()
    named.assert_awaited_once_with(str(dest))
    start.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_shutdown_waits_until_a_cancelled_upload_is_queued(tmp_path):
    chunks, inserting, go_on = [b"", b"audio"], asyncio.Event(), asyncio.Event()

    async def read(_size):
        return chunks.pop()

    async def insert(_path):
        inserting.set()
        await go_on.wait()
        return 7

    start = AsyncMock()
    upload = asyncio.ensure_future(
        upload_store.store_upload(
            read, tmp_path / "a.wav", insert, start, named=AsyncMock(), max_bytes=100, chunk_bytes=10
        )
    )
    await asyncio.wait_for(inserting.wait(), 5)
    upload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await upload
    start.assert_not_awaited()

    go_on.set()
    await asyncio.wait_for(upload_store.finish_uploads(), 5)
    start.assert_awaited_once_with(7)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_a_request_cancelled_during_the_check_still_ends_as_the_check_says(tmp_path, refused):
    chunks, checking, go_on = [b"", b"audio"], asyncio.Event(), threading.Event()
    loop, insert, start = asyncio.get_running_loop(), AsyncMock(return_value=7), AsyncMock()

    async def read(_size):
        return chunks.pop()

    def check(_path):
        loop.call_soon_threadsafe(checking.set)
        assert go_on.wait(5)
        if refused:
            raise ContainerMismatchError("not audio")

    dest = tmp_path / "a.wav"
    upload = asyncio.ensure_future(
        upload_store.store_upload(
            read, dest, insert, start, named=AsyncMock(), max_bytes=100, chunk_bytes=10, check=check
        )
    )
    await asyncio.wait_for(checking.wait(), 5)
    upload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await upload
    removed = await asyncio.to_thread(handover_run._remove_if_left, handover_run.part_path(dest))
    go_on.set()
    await asyncio.wait_for(upload_store.finish_uploads(), 5)
    assert not removed, "another process that starts now must see the file is still in use"
    assert [path.name for path in tmp_path.iterdir()] == ([] if refused else ["a.wav"])
    assert insert.await_count == start.await_count == (0 if refused else 1)


@pytest.mark.asyncio
async def test_a_shutdown_does_not_wait_for_ever(monkeypatch):
    monkeypatch.setattr(upload_store, "_FINISH_WAIT_SECONDS", 0)
    stuck = asyncio.ensure_future(asyncio.Event().wait())
    monkeypatch.setattr(upload_store, "_keeping_tasks", {stuck})
    await asyncio.wait_for(upload_store.finish_uploads(), 5)
    assert not stuck.done()
    stuck.cancel()


@pytest.mark.asyncio
async def test_the_database_closes_after_the_uploads_are_stored(monkeypatch):
    steps = []

    async def run(_name, awaitable):
        await awaitable
        return True

    async def step(name):
        steps.append(name)

    monkeypatch.setattr(upload_store, "finish_uploads", lambda: step("uploads"))
    app = SimpleNamespace(state=SimpleNamespace(transcriber_db=SimpleNamespace(close=lambda: step("closed"))))
    await lifespan_shutdown.stop_state_services(app, SimpleNamespace(run=run))
    assert steps == ["uploads", "closed"]
