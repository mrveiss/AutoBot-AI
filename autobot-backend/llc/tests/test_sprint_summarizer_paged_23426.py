# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: closing a sprint reads its collection in pages, never one whole-collection ``get``."""

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.kb import sprint_summarizer as module
from llc.kb.sprint_summarizer import SprintKbSummarizer

TOTAL = 5


class _Col:
    def __init__(self):
        self.calls = []

    async def get(self, **kwargs):
        self.calls.append(kwargs)
        assert kwargs["limit"] is not None and kwargs["offset"] is not None
        lo, hi = kwargs["offset"], min(TOTAL, kwargs["offset"] + kwargs["limit"])
        return {
            "ids": [f"d{i}" for i in range(lo, hi)],
            "documents": [f"text{i}" for i in range(lo, hi)],
            "metadatas": [{"n": i} for i in range(lo, hi)],
            "embeddings": [[float(i)] for i in range(lo, hi)],
        }


@pytest.mark.asyncio
async def test_fetch_documents_reads_in_pages_and_returns_every_row(monkeypatch):
    monkeypatch.setattr(module, "EMBEDDING_PAGE_SIZE", 2)
    col = _Col()
    kb = AsyncMock()
    kb._async_chroma_client = AsyncMock()
    kb._async_chroma_client.get_collection_or_none = AsyncMock(return_value=col)
    fake_kb_module = MagicMock()
    fake_kb_module.get_knowledge_base = AsyncMock(return_value=kb)
    with patch.dict(sys.modules, {"knowledge": fake_kb_module}):
        docs = await SprintKbSummarizer.__new__(SprintKbSummarizer)._fetch_documents("sprint:xxx")
    assert [d["id"] for d in docs] == [f"d{i}" for i in range(TOTAL)]
    assert docs[3] == {"id": "d3", "document": "text3", "metadata": {"n": 3}, "embedding": [3.0]}
    assert [c["offset"] for c in col.calls] == [0, 2, 4]
    assert all(c["include"] == ["documents", "metadatas", "embeddings"] for c in col.calls)
