# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A staged transcriber store is put in place before the store is opened, never under an open database."""

import types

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
    survivor = os.open(tmp_path / "transcriber.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(survivor, fcntl.LOCK_SH)  # a surviving worker holds the store open
    try:
        assert store_startup._apply_staged_relocation() is False
        assert calls == [], "the replacement worker swapped under a live store"
        fcntl.flock(survivor, fcntl.LOCK_UN)
        os.close(store_startup._held_fd)
        monkeypatch.setattr(store_startup, "_held_fd", None)
        assert store_startup._apply_staged_relocation() is True and calls == [store], "contrast: first worker swaps"
    finally:
        if store_startup._held_fd is not None:
            os.close(store_startup._held_fd)
        os.close(survivor)


def test_a_process_that_only_opens_the_database_still_holds_the_store_shared(tmp_path, monkeypatch):
    """CodeRabbit on #23538: the Celery worker opens the file without claim_store, so a backend swap must see it."""
    import fcntl
    import os

    store = tmp_path / "transcriber"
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
