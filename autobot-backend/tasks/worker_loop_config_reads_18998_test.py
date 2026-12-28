# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18998: what a worker builds on its loop reads the config registry on another thread."""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest

from config.registry import ConfigRegistry
from llc.kb.sprint_summarizer import SprintKbSummarizer
from services import audit_logger
from tasks import knowledge_tasks, memory_tasks

_KEY = "llm.tiered_routing"


class _Stop(BaseException):
    """Ends a call once what is under test has happened; no ``except Exception`` takes it."""


@contextmanager
def _redis_readers():
    """The threads that made a sync registry read of Redis, starting from an empty cache."""
    readers: list[int] = []
    ConfigRegistry.clear_cache()
    with (
        patch.object(ConfigRegistry, "_serving", False),  # a serving registry would not read on the loop at all
        patch.object(
            ConfigRegistry, "_fetch_from_redis", side_effect=lambda key: readers.append(threading.get_ident())
        ),
    ):
        yield readers
    ConfigRegistry.clear_cache()


class _Agent:
    def __init__(self) -> None:
        ConfigRegistry.get(_KEY, {})

    async def extract_facts_from_messages(self, **_kwargs) -> dict:
        return {"facts_count": 2}


@pytest.mark.asyncio
async def test_a_read_made_on_the_loop_is_seen_on_the_loop_thread() -> None:
    """The control: without this the assertions below could not fail."""
    with _redis_readers() as readers:
        ConfigRegistry.get(_KEY, {})

    assert readers == [threading.get_ident()]


@pytest.mark.asyncio
async def test_the_extraction_agent_is_built_off_the_loop() -> None:
    with _redis_readers() as readers, patch("agents.knowledge_extraction_agent.KnowledgeExtractionAgent", _Agent):
        assert await memory_tasks._async_extract_facts("s", "text", "u") == 2

    assert readers and threading.get_ident() not in readers


@pytest.mark.asyncio
async def test_the_audit_logger_is_built_off_the_loop(monkeypatch) -> None:
    monkeypatch.setattr(audit_logger, "_audit_logger", None)
    monkeypatch.setattr(audit_logger.AuditLogger, "_get_vm_name", lambda self: ConfigRegistry.get(_KEY, "vm"))
    with _redis_readers() as readers:
        first = await audit_logger.get_audit_logger()
        assert await audit_logger.get_audit_logger() is first

    assert readers and threading.get_ident() not in readers


class _Indexer:
    _initialized = True
    _collection = None


@pytest.mark.asyncio
async def test_the_orphan_cleanup_builds_its_indexer_off_the_loop() -> None:
    def build() -> _Indexer:
        ConfigRegistry.get(_KEY, {})
        return _Indexer()

    with _redis_readers() as readers, patch("services.knowledge.doc_indexer.get_doc_indexer_service", build):
        assert (await knowledge_tasks._cleanup_orphan_documents_async(True))["status"] == "skipped"

    assert readers and threading.get_ident() not in readers


@pytest.mark.asyncio
async def test_the_sprint_summarizer_builds_its_llm_service_off_the_loop() -> None:
    def build():
        ConfigRegistry.get(_KEY, {})
        llm = AsyncMock()
        llm.chat.side_effect = _Stop  # indexing is not under test
        return llm

    summarizer = SprintKbSummarizer.__new__(SprintKbSummarizer)
    with _redis_readers() as readers, patch("services.llm_service.get_llm_service", build):
        with pytest.raises(_Stop):
            await summarizer._llm_summarize_and_index([], "c", uuid.uuid4(), uuid.uuid4())

    assert readers and threading.get_ident() not in readers
