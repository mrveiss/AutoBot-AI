# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every extracting cognifier reads replies with the shared JSON parser (#17274, the #11587 case)."""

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
from knowledge.pipeline.cognifiers.summarizer import HierarchicalSummarizer
from knowledge.pipeline.models.chunk import ProcessedChunk
from llm_shared.json_utils import extract_json_object

#: A JSON array whose string value holds a raw newline: invalid for plain ``json.loads``.
_REPLY = '[{"note": "first line\nsecond line"}]'

_CASES = {
    "fact": (FactExtractor, "_convert_to_facts", lambda chunk, context: (chunk, context)),
    "entity": (EntityExtractor, "_convert_to_entities", lambda chunk, context: (chunk, context)),
    "event": (EventExtractor, "_convert_to_events", lambda chunk, context: (chunk, {}, context)),
    "relationship": (RelationshipExtractor, "_convert_to_relationships", lambda chunk, context: (chunk, [], {})),
    "causal": (CausalRelationshipExtractor, "_convert_to_causal_edges", lambda chunk, context: (chunk, context)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_CASES))
async def test_a_literal_newline_in_a_string_is_extracted(name, monkeypatch):
    extractor_class, convert_name, arguments = _CASES[name]
    extractor = extractor_class()
    reply = SimpleNamespace(content=_REPLY, error=None, metadata={})
    extractor.llm = SimpleNamespace(chat=AsyncMock(return_value=reply))
    seen = []
    monkeypatch.setattr(extractor, convert_name, lambda raw, *_: seen.extend(raw) or [])
    chunk = ProcessedChunk(content="text", document_id=uuid4(), chunk_index=0)
    context = PipelineContext()
    context.document_id = chunk.document_id

    await extractor._extract_from_chunk(*arguments(chunk, context))

    assert seen == [{"note": "first line\nsecond line"}]


@pytest.mark.asyncio
async def test_a_list_reply_keeps_the_summary_text():
    summarizer = HierarchicalSummarizer()
    summarizer.llm = SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(content="[1]", error=None)))

    assert (await summarizer._generate_parsed("prompt"))["summary"] == "[1]"


def test_the_json_tagged_fence_wins_over_an_untagged_one():
    reply = 'Run this:\n```\nls -l\n```\nThe result:\n```json\n{"facts": 1}\n```'

    assert extract_json_object(reply) == {"facts": 1}


@pytest.mark.parametrize("opening", ["``` json", "```\njson"])
def test_a_json_tag_set_apart_from_the_fence_is_not_part_of_the_reply(opening):
    assert extract_json_object(f'{opening}\n{{"facts": 1}}\n```') == {"facts": 1}
