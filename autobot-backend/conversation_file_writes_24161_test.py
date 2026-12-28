# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Stored conversation files: write locks across workers, whole-file updates, cleanup, long names (#24161)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from redis.exceptions import ConnectionError as RedisConnectionError

import conversation_file_manager
import conversation_file_quota
import conversation_file_route_api as route_api
import conversation_file_transfer
from autobot_shared.generated_file_output import fit_filename, write_atomically
from conversation_file_manager import ConversationFileManager

_SESSION = "s-writes"
_BODY = b"first version\n"


def _manager(tmp_path, monkeypatch) -> ConversationFileManager:
    manager = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    monkeypatch.setattr(manager, "_get_redis_sessions", AsyncMock(side_effect=RedisConnectionError("down")))
    return manager


def _fail_instead_of_waiting(manager, monkeypatch) -> None:
    """A writer that meets another's write lock raises at once, so no test depends on timing."""
    connect = manager._get_async_db_connection

    async def impatient():
        connection = await connect()
        await connection.execute("PRAGMA busy_timeout = 0")
        return connection

    monkeypatch.setattr(manager, "_get_async_db_connection", impatient)


@pytest_asyncio.fixture
async def manager(tmp_path, monkeypatch):
    built = _manager(tmp_path, monkeypatch)
    built._initialize_schema()
    return built


async def _add(manager, name="notes.txt", body=_BODY) -> str:
    return (await manager.add_file(_SESSION, body, name, mime_type="text/plain", uploaded_by="alice"))["file_id"]


def _stored(tmp_path) -> list:
    return sorted(path for path in (tmp_path / "storage").rglob("*") if path.is_file())


@pytest.mark.asyncio
async def test_an_edit_from_another_worker_cannot_land_between_the_compare_and_the_removal(
    manager, tmp_path, monkeypatch
):
    file_id = await _add(manager)
    other = _manager(tmp_path, monkeypatch)
    _fail_instead_of_waiting(other, monkeypatch)
    hashed, go = threading.Event(), threading.Event()
    real_hash = route_api._sha256_on_disk

    def paused(path):
        digest = real_hash(path)
        hashed.set()
        assert go.wait(10)
        return digest

    monkeypatch.setattr(route_api, "_sha256_on_disk", paused)
    sent = hashlib.sha256(_BODY).hexdigest()
    removal = asyncio.create_task(manager.delete_file(_SESSION, file_id, "alice", only_if_sha256=sent))
    assert await asyncio.to_thread(hashed.wait, 10)
    try:
        with pytest.raises(RuntimeError, match="locked"):
            await other.update_file_content(_SESSION, file_id, "second version")
    finally:
        go.set()
    assert await removal


@pytest.mark.asyncio
async def test_a_removal_from_another_worker_cannot_land_inside_an_edit(manager, tmp_path, monkeypatch):
    file_id = await _add(manager)
    other = _manager(tmp_path, monkeypatch)
    _fail_instead_of_waiting(other, monkeypatch)
    looked, go = asyncio.Event(), asyncio.Event()
    lookup = manager._lookup_session_file

    async def paused(*args):
        row = await lookup(*args)
        looked.set()
        await go.wait()
        return row

    monkeypatch.setattr(manager, "_lookup_session_file", paused)
    edit = asyncio.create_task(manager.update_file_content(_SESSION, file_id, "second version"))
    await asyncio.wait_for(looked.wait(), 10)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            await other.delete_file(_SESSION, file_id, "alice", only_if_sha256=hashlib.sha256(_BODY).hexdigest())
    finally:
        go.set()
    await edit


@pytest.mark.asyncio
async def test_an_update_swaps_the_file_in_whole_and_keeps_its_mode(manager, tmp_path):
    file_id = await _add(manager)
    (path,) = _stored(tmp_path)
    path.chmod(0o640)
    before = path.stat().st_ino
    with open(path, "rb") as reader:
        await manager.update_file_content(_SESSION, file_id, "second version")
        assert reader.read() == _BODY  # a reader without the lock keeps a whole file
    stored = await asyncio.to_thread(path.read_bytes)
    assert (stored, path.stat().st_mode & 0o777) == (b"second version", 0o640)
    assert path.stat().st_ino != before and _stored(tmp_path) == [path]


@pytest.mark.asyncio
async def test_a_failed_update_leaves_the_file_and_no_temporary_file(manager, tmp_path, monkeypatch):
    file_id = await _add(manager)

    def refuse(*_args):
        raise OSError("no space left")

    monkeypatch.setattr("autobot_shared.generated_file_output.os.replace", refuse)
    with pytest.raises(RuntimeError):
        await manager.update_file_content(_SESSION, file_id, "second version")
    assert [await asyncio.to_thread(path.read_bytes) for path in _stored(tmp_path)] == [_BODY]


@pytest.mark.parametrize("how", ["add", "copy"])
@pytest.mark.asyncio
async def test_a_cancel_before_the_commit_leaves_no_bytes(manager, tmp_path, monkeypatch, how):
    source = await _add(manager) if how == "copy" else None
    held = _stored(tmp_path)
    monkeypatch.setattr(manager, "_insert_file_record", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await (manager.copy_file(_SESSION, source) if source else _add(manager))
    assert _stored(tmp_path) == held


@pytest.mark.parametrize("how", ["add", "copy"])
@pytest.mark.asyncio
async def test_a_cancel_after_the_commit_keeps_the_recorded_bytes(manager, tmp_path, monkeypatch, how):
    source = await _add(manager) if how == "copy" else None
    monkeypatch.setattr(manager, "_invalidate_session_cache", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await (manager.copy_file(_SESSION, source) if source else _add(manager))
    assert len(_stored(tmp_path)) == (2 if source else 1)


@pytest.mark.asyncio
async def test_a_long_cyrillic_name_is_stored_copied_edited_and_shared(manager, tmp_path, monkeypatch):
    name = "ж" * 122 + ".txt"  # 248 bytes: fits a file name, but not behind the stored name's prefix
    monkeypatch.setattr("conversation_file_transfer.shared_root", lambda: tmp_path / "shared")
    file_id = await _add(manager, name)
    copied = (await manager.copy_file(_SESSION, file_id))["file_id"]
    await manager.update_file_content(_SESSION, copied, "second version")
    for path in _stored(tmp_path):
        assert len(path.name.encode("utf-8")) <= 255 and path.name.endswith("ж.txt")
    result = await manager.transfer_files(_SESSION, [file_id, copied], "shared")
    assert result["total_failed"] == 0, result
    assert len(list((tmp_path / "shared").iterdir())) == 2


@pytest.mark.asyncio
async def test_a_cancel_during_an_update_still_commits_it_and_drops_the_cached_list(manager, monkeypatch):
    file_id = await _add(manager)
    writing, go = threading.Event(), threading.Event()
    real_write = conversation_file_manager.write_atomically

    def paused(*args):
        writing.set()
        assert go.wait(10)
        real_write(*args)

    monkeypatch.setattr(conversation_file_manager, "write_atomically", paused)
    dropped = AsyncMock()
    monkeypatch.setattr(manager, "_invalidate_session_cache", dropped)
    update = asyncio.create_task(manager.update_file_content(_SESSION, file_id, "second version"))
    assert await asyncio.to_thread(writing.wait, 10)
    update.cancel()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await update
    dropped.assert_awaited_once_with(_SESSION)
    assert (await manager.get_file_info(_SESSION, file_id))["size"] == len(b"second version")


def test_a_name_with_surrogate_escapes_is_cut_and_written(tmp_path):
    name = os.fsdecode(b"\xff" * 300) + ".txt"
    cut = fit_filename(name)
    assert len(os.fsencode(cut)) <= 255 and cut.endswith(".txt")
    write_atomically(tmp_path / cut, "body")
    assert (tmp_path / cut).read_text(encoding="utf-8") == "body"


@pytest.mark.parametrize("how", ["add", "copy"])
@pytest.mark.asyncio
async def test_a_second_cancel_does_not_interrupt_the_clean_up(manager, tmp_path, monkeypatch, how):
    source = await _add(manager) if how == "copy" else None
    held = _stored(tmp_path)
    writing, cleaning, go = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stuck(*_args):
        writing.set()
        await asyncio.Event().wait()

    connect = manager._get_async_db_connection

    async def slow_rollback():
        connection = await connect()
        rollback = connection.rollback

        async def paused():
            cleaning.set()
            await go.wait()
            await rollback()

        connection.rollback = paused
        return connection

    monkeypatch.setattr(manager, "_insert_file_record", stuck)
    monkeypatch.setattr(manager, "_get_async_db_connection", slow_rollback)
    work = asyncio.create_task(manager.copy_file(_SESSION, source) if source else _add(manager))
    await asyncio.wait_for(writing.wait(), 10)
    work.cancel()
    await asyncio.wait_for(cleaning.wait(), 10)
    work.cancel()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert _stored(tmp_path) == held


@pytest.mark.asyncio
async def test_a_clean_up_that_runs_out_of_time_keeps_the_first_error(tmp_path, monkeypatch):
    class _Stuck:
        async def rollback(self):
            await asyncio.Event().wait()

    monkeypatch.setattr(conversation_file_quota.TimingConstants, "SHORT_TIMEOUT", 0.01)
    with pytest.raises(conversation_file_quota.UploadRefused):
        try:
            raise conversation_file_quota.UploadRefused("full", "full")
        except conversation_file_quota.UploadRefused:
            await conversation_file_quota.abandon(_Stuck(), tmp_path / "gone.txt")
            raise


@pytest.mark.asyncio
async def test_whole_files_are_hashed_and_decoded_off_the_event_loop(manager, tmp_path, monkeypatch):
    loop_thread, seen = threading.get_ident(), []

    def noting(name, real):
        def wrapper(*args):
            seen.append((name, threading.get_ident() != loop_thread))
            return real(*args)

        return wrapper

    kb = SimpleNamespace(add_document=AsyncMock(return_value={"status": "success"}))
    monkeypatch.setattr(conversation_file_transfer, "get_knowledge_base_async", AsyncMock(return_value=kb))
    decode = noting("decode", conversation_file_transfer._decode_and_hash)
    monkeypatch.setattr(conversation_file_transfer, "_decode_and_hash", decode)
    monkeypatch.setattr(manager, "_compute_file_hash", noting("hash", manager._compute_file_hash))
    made = (await manager.create_file(_SESSION, "made.txt", "text"))["file_id"]
    await manager.copy_file(_SESSION, made)
    await manager.update_file_content(_SESSION, made, "changed")
    await manager.transfer_files(_SESSION, [made], "kb", copy=True, principal={"username": "a", "user_id": "u-a"})
    assert [name for name, _off in seen] == ["hash", "hash", "hash", "decode"]
    assert all(off for _name, off in seen), seen
