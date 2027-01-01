# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The async duplicate scan reads and compares off the event loop (#21004)."""

import asyncio
import threading

import pytest

from api.codebase_analytics.duplicate_detector import DuplicateCodeDetector


@pytest.mark.asyncio
async def test_walk_reads_and_comparison_run_off_the_loop(tmp_path, monkeypatch):
    await asyncio.to_thread((tmp_path / "one.py").write_text, "def f():\n    return 1\n", encoding="utf-8")
    detector = DuplicateCodeDetector(project_root=str(tmp_path), use_semantic_analysis=False)
    threads: dict = {}

    def spy(name):
        real = getattr(detector, name)

        def run(*args):
            threads[name] = threading.get_ident()
            return real(*args)

        monkeypatch.setattr(detector, name, run)

    for name in ("_get_files_to_scan", "_extract_all_blocks", "_find_similar_duplicates"):
        spy(name)

    analysis = await detector.run_analysis_async()

    assert analysis.files_analyzed == 1
    assert len(threads) == 3
    assert threading.get_ident() not in threads.values()
