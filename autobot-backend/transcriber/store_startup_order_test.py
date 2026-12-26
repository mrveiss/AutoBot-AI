# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A staged transcriber store is put in place before the store is opened, never under an open database."""

import asyncio
import types
from unittest.mock import AsyncMock

import pytest

from transcriber import store_startup


@pytest.mark.asyncio
async def test_the_swap_runs_before_the_store_is_opened(monkeypatch):
    order = []

    async def _open(_app):
        order.append("open")

    async def _propose():
        order.append("propose")

    monkeypatch.setattr(store_startup, "_apply_staged_relocation", lambda: order.append("swap") or True)
    monkeypatch.setattr(store_startup, "_open_store", _open)
    monkeypatch.setattr("transcriber.store_relocation_proposal.propose_store_relocation", _propose)
    await store_startup.init_transcriber_store(types.SimpleNamespace())
    assert order == ["swap", "open", "propose"]


@pytest.mark.asyncio
async def test_a_failing_swap_does_not_stop_the_store_from_opening(monkeypatch):
    order = []

    def _swap():
        raise OSError("disk full")

    async def _open(_app):
        order.append("open")

    monkeypatch.setattr(store_startup, "_apply_staged_relocation", _swap)
    monkeypatch.setattr(store_startup, "_open_store", _open)
    monkeypatch.setattr("transcriber.store_relocation_proposal.propose_store_relocation", _noop)
    await store_startup.init_transcriber_store(types.SimpleNamespace())
    assert order == ["open"]


async def _noop():
    return None


@pytest.mark.asyncio
async def test_switched_off_the_store_is_neither_moved_nor_opened(monkeypatch):
    touched = []
    monkeypatch.setenv("TRANSCRIBER_ENABLED", "false")
    monkeypatch.setattr(store_startup, "_apply_staged_relocation", lambda: touched.append("swap"))
    monkeypatch.setattr(store_startup, "_open_store", lambda _app: touched.append("open"))
    await store_startup.init_transcriber_store(types.SimpleNamespace())
    assert touched == []


def test_a_worker_that_finds_the_store_held_never_swaps(tmp_path, monkeypatch):
    """CodeRabbit on #23538: a replacement worker must not swap under the workers that still have the store open."""
    import fcntl
    import os

    from services import transcriber_store_transfer as transfer

    store = tmp_path / "transcriber"
    calls = []
    monkeypatch.setattr("transcriber.upload_security.store_location_overridden", lambda: False)
    monkeypatch.setattr("transcriber.upload_security.transcriber_data_dir", lambda: store)
    monkeypatch.setattr(transfer, "apply_staged_store", lambda new: calls.append(new) or True)
    monkeypatch.setattr(store_startup, "_held_fd", None)
    monkeypatch.setattr(store_startup, "_recopies", [])
    survivor = os.open(tmp_path / "transcriber.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(survivor, fcntl.LOCK_SH)  # a surviving worker holds the store open
    try:
        assert store_startup._apply_staged_relocation() is False
        assert calls == [], "the replacement worker swapped under a live store"
        fcntl.flock(survivor, fcntl.LOCK_UN)
        os.close(store_startup._held_fd)
        monkeypatch.setattr(store_startup, "_held_fd", None)
        assert store_startup._apply_staged_relocation() is True and calls == [store], "contrast: first worker swaps"
        assert [ok for ok, _text, _id in store_startup._recopies] == [True], "the swap is noted for the approval"
    finally:
        if store_startup._held_fd is not None:
            os.close(store_startup._held_fd)
        os.close(survivor)


def test_a_process_that_only_opens_the_database_still_holds_the_store_shared(tmp_path, monkeypatch):
    """CodeRabbit on #23538: the Celery worker opens the file without claim_store, so a backend swap must see it."""
    import fcntl
    import os

    store = tmp_path / "transcriber"
    monkeypatch.setattr("transcriber.upload_security.store_location_overridden", lambda: False)
    monkeypatch.setattr(store_startup, "_held_fd", None)
    store_startup.hold_store_shared(store)
    probe = os.open(tmp_path / "transcriber.lock", os.O_RDWR)
    try:
        with pytest.raises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a would-be swapper cannot take it exclusively
        os.close(store_startup._held_fd)
        monkeypatch.setattr(store_startup, "_held_fd", None)
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)  # contrast: with no hold the swapper succeeds
    finally:
        os.close(probe)


def test_the_shared_hold_gives_up_on_a_swapper_that_never_lets_go(tmp_path, monkeypatch):
    """#23538 review: a hung swapper must fail the open with a clear error, not hang every caller."""
    import fcntl
    import os

    store = tmp_path / "transcriber"
    monkeypatch.setattr("transcriber.upload_security.store_location_overridden", lambda: False)
    monkeypatch.setattr(store_startup, "_held_fd", None)
    monkeypatch.setattr(store_startup, "HOLD_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(store_startup, "HOLD_RETRY_SECONDS", 0.01)
    swapper = os.open(tmp_path / "transcriber.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(swapper, fcntl.LOCK_EX)
    try:
        with pytest.raises(TimeoutError, match="still locked"):
            store_startup.hold_store_shared(store)
        fcntl.flock(swapper, fcntl.LOCK_UN)
        store_startup.hold_store_shared(store)  # contrast: once the swapper lets go the hold is taken
    finally:
        os.close(swapper)
        if store_startup._held_fd is not None:
            os.close(store_startup._held_fd)


def test_an_explicit_store_location_takes_no_shared_hold(tmp_path, monkeypatch):
    """#23538 review: the database is outside the data directory then, so no lock file is made or held."""
    store = tmp_path / "transcriber"
    monkeypatch.setattr(store_startup, "_held_fd", None)
    monkeypatch.setattr("transcriber.upload_security.store_location_overridden", lambda: True)
    store_startup.hold_store_shared(store)
    assert store_startup._held_fd is None and not (tmp_path / "transcriber.lock").exists()
    monkeypatch.setattr("transcriber.upload_security.store_location_overridden", lambda: False)
    store_startup.hold_store_shared(store)  # contrast: the default location is held
    assert store_startup._held_fd is not None
    import os

    os.close(store_startup._held_fd)


@pytest.mark.asyncio
async def test_a_store_still_being_moved_at_startup_is_opened_once_the_mover_lets_go(tmp_path, monkeypatch):
    """#23538 review: never opened without the hold; #23771 review: nor left closed until a restart."""
    import fcntl
    import os

    order, opened = [], asyncio.Event()

    def _swap():
        raise TimeoutError("still locked")

    async def _open(_app):
        order.append("open")
        opened.set()

    store = tmp_path / "transcriber"
    monkeypatch.setattr("transcriber.upload_security.transcriber_data_dir", lambda: store)
    monkeypatch.setattr("transcriber.store_relocation_proposal.propose_store_relocation", _noop)
    monkeypatch.setattr(store_startup, "_held_fd", None)
    monkeypatch.setattr(store_startup, "HOLD_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(store_startup, "_apply_staged_relocation", _swap)
    monkeypatch.setattr(store_startup, "_open_store", _open)
    refused, asked = asyncio.Event(), store_startup._shared_hold_now
    loop = asyncio.get_running_loop()

    def _asked(path):
        held = asked(path)
        if not held:
            loop.call_soon_threadsafe(refused.set)
        return held

    monkeypatch.setattr(store_startup, "_shared_hold_now", _asked)
    mover = os.open(tmp_path / "transcriber.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(mover, fcntl.LOCK_EX)
    app = types.SimpleNamespace(state=types.SimpleNamespace())
    try:
        await store_startup.init_transcriber_store(app)
        await asyncio.wait_for(refused.wait(), 5)
        assert order == []  # asked while the mover held it, and not opened
        fcntl.flock(mover, fcntl.LOCK_UN)
        await asyncio.wait_for(opened.wait(), 5)
        await asyncio.wait_for(app.state.transcriber_open_task, 5)
        assert order == ["open"]
    finally:
        app.state.transcriber_open_task.cancel()
        os.close(mover)
        if store_startup._held_fd is not None:
            os.close(store_startup._held_fd)


@pytest.mark.asyncio
@pytest.mark.parametrize(("wait", "pause"), [(0.0, 0.1), (2.0, 2.0), (60.0, 5.0)])
async def test_the_attempts_to_open_later_always_pause(tmp_path, monkeypatch, wait, pause):
    """A configured wait of 0 means no waiting at startup, not a busy loop afterwards."""
    answers, pauses = [False, True], []

    async def _pause(seconds):
        pauses.append(seconds)

    async def _open(_app):
        return None

    monkeypatch.setattr("transcriber.upload_security.transcriber_data_dir", lambda: tmp_path / "transcriber")
    monkeypatch.setattr(store_startup, "HOLD_WAIT_SECONDS", wait)
    monkeypatch.setattr(store_startup, "_shared_hold_now", lambda _store: answers.pop(0))
    monkeypatch.setattr(store_startup, "_open_and_propose", _open)
    monkeypatch.setattr(store_startup.asyncio, "sleep", _pause)
    await store_startup._open_once_free(types.SimpleNamespace())
    assert pauses == [pause]


@pytest.mark.asyncio
async def test_a_request_while_the_store_is_not_open_is_told_to_try_again():
    from fastapi import HTTPException

    from transcriber.deps import get_transcriber_db_from_request

    state = types.SimpleNamespace()
    request = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
    with pytest.raises(HTTPException) as refused:
        await get_transcriber_db_from_request(request)
    assert refused.value.status_code == 503
    state.transcriber_db = object()  # contrast: an open store is handed over
    assert await get_transcriber_db_from_request(request) is state.transcriber_db


def test_the_claim_waits_a_bounded_time_and_never_sleeps_past_the_deadline(tmp_path, monkeypatch):
    """#23538 review: claim_store's shared wait was an unbounded LOCK_SH, and a long retry overshot a short wait."""
    import fcntl
    import os
    import time

    store = tmp_path / "transcriber"
    monkeypatch.setattr(store_startup, "_held_fd", None)
    monkeypatch.setattr(store_startup, "HOLD_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(store_startup, "HOLD_RETRY_SECONDS", 10.0)
    swapper = os.open(tmp_path / "transcriber.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(swapper, fcntl.LOCK_EX)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            store_startup.claim_store(store)
        assert time.monotonic() - started < 2  # a 10s retry sleep would have overshot the 0.2s wait
        fcntl.flock(swapper, fcntl.LOCK_UN)
        assert store_startup.claim_store(store) is True  # contrast: free lock is claimed exclusively
    finally:
        os.close(swapper)
        if store_startup._held_fd is not None:
            os.close(store_startup._held_fd)


@pytest.mark.asyncio
async def test_the_copy_taken_again_at_startup_is_recorded_on_its_approval(monkeypatch):
    recorded = []

    def _swap():
        store_startup._recopies.append((True, "copied again", "a1"))
        return True

    async def _record(*, ok, body, approval_id):
        recorded.append((ok, body, approval_id))

    async def _open(_app):
        return None

    monkeypatch.setattr(store_startup, "_recopies", [])
    monkeypatch.setattr(store_startup, "_apply_staged_relocation", _swap)
    monkeypatch.setattr(store_startup, "_open_store", _open)
    monkeypatch.setattr("transcriber.store_relocation_proposal.record_recopy", _record)
    monkeypatch.setattr("transcriber.store_relocation_proposal.propose_store_relocation", _noop)
    await store_startup.init_transcriber_store(types.SimpleNamespace())
    assert recorded == [(True, "copied again", "a1")]


@pytest.mark.asyncio
async def test_a_copy_is_recorded_even_when_the_store_is_then_not_opened_and_kept_until_it_is(monkeypatch):
    recorded, fail = [], [True]

    def _swap():
        store_startup._recopies.append((True, "copied again", "a1"))
        raise TimeoutError("busy")

    async def _record(*, ok, body, approval_id):
        if fail:
            fail.pop()
            raise OSError("database down")
        recorded.append((ok, body, approval_id))

    monkeypatch.setattr(store_startup, "_recopies", [])
    monkeypatch.setattr(store_startup, "_apply_staged_relocation", _swap)
    monkeypatch.setattr(store_startup, "_open_later", lambda _app: None)
    monkeypatch.setattr("transcriber.store_relocation_proposal.record_recopy", _record)

    monkeypatch.setattr(store_startup, "_RECORD_FIRST_PAUSE_SECONDS", 0)
    app = types.SimpleNamespace(state=types.SimpleNamespace())

    await store_startup.init_transcriber_store(app)
    assert store_startup._recopies == [(True, "copied again", "a1")] and not recorded  # not lost by a failed write

    await asyncio.wait_for(app.state.transcriber_recopy_task, 5)  # startup itself has arranged the next attempt
    assert recorded == [(True, "copied again", "a1")] and not store_startup._recopies


@pytest.mark.asyncio
async def test_opening_the_store_removes_partial_copies_left_in_the_upload_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_DB_PATH", raising=False)
    cleaned = []
    monkeypatch.setattr("transcriber.handover_run.remove_abandoned_parts", cleaned.append)
    retried = AsyncMock()
    monkeypatch.setattr("transcriber.handover_run.remove_audio", retried)
    app = types.SimpleNamespace(state=types.SimpleNamespace())
    await store_startup._open_store(app)
    try:
        await asyncio.wait_for(app.state.transcriber_removal_task, 5)  # a task: the start did not wait
        retried.assert_awaited_once_with(app.state.transcriber_db, [])
        assert [str(folder) for folder in cleaned] == [app.state.transcriber_upload_dir]
    finally:
        await app.state.transcriber_db.close()
