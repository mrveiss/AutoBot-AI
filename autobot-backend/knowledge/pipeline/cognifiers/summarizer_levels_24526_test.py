# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both summarizers build the same three linked levels; only the summarizing call differs (#24526)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from knowledge.pipeline.cognifiers.recursive_summarizer import RecursiveSummarizer
from knowledge.pipeline.cognifiers.summarizer import HierarchicalSummarizer
from knowledge.pipeline.models.summary import Summary

_SUMMARIZERS = [HierarchicalSummarizer, RecursiveSummarizer]


def _bare(cls):
    summarizer = object.__new__(cls)
    summarizer.chunk_max_words = summarizer.section_max_words = summarizer.document_max_words = 50
    summarizer.section_size = 2
    summarizer.max_refinement_depth = 0
    return summarizer


@pytest.mark.parametrize("cls", _SUMMARIZERS)
async def test_the_three_levels_are_linked(cls):
    async def _fake(text, source_chunk_ids, document_id, level, max_words, entity_map):
        return Summary(
            content=level,
            level=level,
            source_chunk_ids=source_chunk_ids,
            source_document_id=document_id,
            word_count=1,
            compression_ratio=1.0,
        )

    summarizer = _bare(cls)
    summarizer._summarize_text = _fake
    document = uuid4()
    chunks = [SimpleNamespace(id=uuid4(), content="text", document_id=document) for _ in range(3)]
    context = SimpleNamespace(chunks=chunks, entities=[], document_id=document, embeddings=None, summaries=[])

    await summarizer.process(context)

    levels = [s.level for s in context.summaries]
    assert levels == ["chunk"] * 3 + ["section"] * 2 + ["document"]
    assert context.summaries[0].parent_summary_id == context.summaries[3].id
    assert context.summaries[3].parent_summary_id == context.summaries[-1].id


def _answering(content):
    summarizer = _bare(HierarchicalSummarizer)
    reply = SimpleNamespace(content=content, error=None)
    summarizer.llm = SimpleNamespace(chat=AsyncMock(return_value=reply))
    return summarizer


async def test_an_empty_answer_stores_no_summary():
    assert await _answering("")._summarize_text("some text", [uuid4()], uuid4(), "chunk", 50, {}) is None


async def test_an_unparsable_answer_is_stored_as_the_summary_text():
    stored = await _answering("plain words")._summarize_text("some text", [uuid4()], uuid4(), "chunk", 50, {})

    assert stored.content == "plain words"
