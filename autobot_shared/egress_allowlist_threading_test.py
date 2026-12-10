# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A provider refresh never publishes across a mutation made on another thread (#19822)."""

import asyncio
import threading

import pytest

from autobot_shared import egress_allowlist as al


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.setattr(al, "_ssot_service_urls", lambda: ["http://127.0.0.1:8001"])
    al.reset_internal_origin_state()
    yield
    al.reset_internal_origin_state()


@pytest.mark.asyncio
async def test_invalidation_from_another_thread_blocks_the_publish():
    """The mutator holds ``_state_lock`` (as another thread would) while the refresh reaches its publish step."""

    async def provider():
        return ["http://10.8.8.8:8095"]

    al.register_internal_origin_provider(provider)
    done = threading.Event()

    def invalidate_from_thread():
        al.invalidate_internal_origin_cache()
        done.set()

    with al._state_lock:
        worker = threading.Thread(target=invalidate_from_thread)
        worker.start()
        # fixed sleep on purpose (#16255): the thread staying blocked on the held lock for a window is the subject; a blocked thread emits no event to wait on
        await asyncio.sleep(0.05)
        assert not done.is_set()  # the mutation waits for the lock: it cannot interleave with a publish
    worker.join(timeout=5)
    assert done.is_set()
    assert al.internal_origins_snapshot_if_complete() is None  # cache cold after the invalidation
