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
