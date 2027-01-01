# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The documentation sync scans in one thread and never judges the root's own path (#21004)."""

import asyncio
import threading

import pytest

import knowledge_sync_incremental as sync_module


@pytest.mark.asyncio
async def test_root_below_skipped_names_is_scanned_off_the_loop(tmp_path, monkeypatch):
    root = tmp_path / "node_modules" / "site.github.io"
    for name in ("docs/kept.md", "docs/node_modules/skipped.md", "docs/.hidden/skipped.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread((root / name).write_text, "text", encoding="utf-8")
    threads: list = []
    real = sync_module.should_exclude_file

    def spying(*args):
        threads.append(threading.get_ident())
        return real(*args)

    monkeypatch.setattr(sync_module, "should_exclude_file", spying)
    sync = sync_module.IncrementalKnowledgeSync.__new__(sync_module.IncrementalKnowledgeSync)
    sync.project_root = root
    sync.doc_patterns = ["docs/**/*.md"]

    assert await sync._scan_files() == [root / "docs" / "kept.md"]
    assert threads and threading.get_ident() not in threads
