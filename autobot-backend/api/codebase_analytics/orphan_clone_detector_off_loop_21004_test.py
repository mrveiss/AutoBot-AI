# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sizing the orphan clones does not run on the event loop (#21004)."""

import threading

import pytest

from api.codebase_analytics import orphan_clone_detector as detector


@pytest.mark.asyncio
async def test_clone_sizes_are_read_off_the_loop(tmp_path, monkeypatch):
    (tmp_path / "orphan-id").mkdir()
    monkeypatch.setattr(detector, "CODE_SOURCES_BASE", tmp_path)
    monkeypatch.setenv("AUTOBOT_ORPHAN_GRACE_HOURS", "0")

    async def no_known_ids():
        return set()

    threads: list = []

    def size(_path):
        threads.append(threading.get_ident())
        return 0

    monkeypatch.setattr(detector, "registered_source_ids", no_known_ids)
    monkeypatch.setattr(detector, "_dir_size_bytes", size)

    candidates = await detector._list_candidates()

    assert [c.id for c in candidates] == ["orphan-id"]
    assert threads and threading.get_ident() not in threads
