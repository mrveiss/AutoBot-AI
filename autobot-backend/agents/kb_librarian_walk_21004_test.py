# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Auto-learning reads the project once, off the loop, without the skipped directories (#21004)."""

import asyncio
import threading
from types import SimpleNamespace
from unittest import mock

import pytest

from agents import kb_librarian_agent as librarian


@pytest.mark.asyncio
async def test_auto_learning_imports_each_document_once_in_one_walk(tmp_path, monkeypatch):
    root = tmp_path / "venv" / "project"
    for name in ("docs/a.md", "config/b.yaml", "node_modules/pkg/skipped.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread((root / name).write_text, "text", encoding="utf-8")
    walk_threads: list = []
    real = librarian.discover_files

    def spying(*args):
        walk_threads.append(threading.get_ident())
        return real(*args)

    monkeypatch.setattr(librarian, "discover_files", spying)
    monkeypatch.setattr(librarian, "PATH", SimpleNamespace(PROJECT_ROOT=root))
    agent = librarian.KBLibrarianAgent.__new__(librarian.KBLibrarianAgent)
    agent._import_document = mock.AsyncMock()
    agent._resolve_kb = mock.AsyncMock(return_value=mock.Mock(populate_knowledge_base=mock.AsyncMock()))

    await agent._trigger_auto_learning("what is redis?")

    imported = [call.args[0] for call in agent._import_document.await_args_list]
    assert sorted(imported) == sorted([str(root / "config" / "b.yaml"), str(root / "docs" / "a.md")])
    assert len(walk_threads) == 1 and walk_threads[0] != threading.get_ident()
