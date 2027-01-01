# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The five extracting cognifiers fail the same way on one chunk (#24526, #10645)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from knowledge.pipeline.base import PipelineContext
from knowledge.pipeline.cognifiers.causal_relationship_extractor import CausalRelationshipExtractor
from knowledge.pipeline.cognifiers.entity_extractor import EntityExtractor
from knowledge.pipeline.cognifiers.event_extractor import EventExtractor
from knowledge.pipeline.cognifiers.fact_extractor import FactExtractor
from knowledge.pipeline.cognifiers.relationship_extractor import RelationshipExtractor
from knowledge.pipeline.models.chunk import ProcessedChunk

_CASES = {
    "causal": (CausalRelationshipExtractor, lambda chunk, context: (chunk, context)),
    "entity": (EntityExtractor, lambda chunk, context: (chunk, context)),
    "event": (EventExtractor, lambda chunk, context: (chunk, {}, context)),
    "fact": (FactExtractor, lambda chunk, context: (chunk, context)),
    "relationship": (RelationshipExtractor, lambda chunk, context: (chunk, [], {})),
}


async def _extract(name, chat):
    extractor_class, arguments = _CASES[name]
    extractor = extractor_class()
    extractor.llm = SimpleNamespace(chat=chat)
    chunk = ProcessedChunk(content="text", document_id=uuid4(), chunk_index=0)
    context = PipelineContext()
    context.document_id = chunk.document_id
    return await extractor._extract_from_chunk(*arguments(chunk, context))


@pytest.mark.parametrize("name", sorted(_CASES))
async def test_an_unparsable_reply_raises(name):
    reply = SimpleNamespace(content="not json at all", error=None)

    with pytest.raises(json.JSONDecodeError):
        await _extract(name, AsyncMock(return_value=reply))


@pytest.mark.parametrize("name", sorted(_CASES))
async def test_a_failed_call_extracts_nothing(name):
    assert await _extract(name, AsyncMock(side_effect=RuntimeError("timeout"))) == []
