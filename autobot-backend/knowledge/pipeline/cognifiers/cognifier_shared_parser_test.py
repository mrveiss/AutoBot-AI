# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cognifiers parse model replies with the shared JSON parser (#17274).

Each reply below holds a literal newline inside a JSON string, which a plain
``json.loads`` rejects (#11587).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from knowledge.pipeline.base import PipelineContext
from knowledge.pipeline.cognifiers import causal_relationship_extractor as causal_module
from knowledge.pipeline.cognifiers import llm_utils
from knowledge.pipeline.cognifiers.causal_relationship_extractor import CausalRelationshipExtractor
from knowledge.pipeline.cognifiers.entity_extractor import EntityExtractor
from knowledge.pipeline.cognifiers.event_extractor import EventExtractor
from knowledge.pipeline.cognifiers.fact_extractor import FactExtractor
from knowledge.pipeline.cognifiers.llm_utils import parse_llm_json_response, reply_items
from knowledge.pipeline.cognifiers.recursive_summarizer import RecursiveSummarizer
from knowledge.pipeline.cognifiers.relationship_extractor import RelationshipExtractor
from knowledge.pipeline.cognifiers.summarizer import HierarchicalSummarizer
from knowledge.pipeline.models.chunk import ProcessedChunk
from knowledge.pipeline.models.entity import Entity
from knowledge.pipeline.registry import TaskRegistry
from knowledge.pipeline.runner import PipelineRunner

_TWO_LINES = "line one\nline two"


def _llm(reply: str) -> SimpleNamespace:
    response = SimpleNamespace(content=reply, error=None, metadata={})
    return SimpleNamespace(chat=AsyncMock(return_value=response))


def _raw_newline_json(value: object) -> str:
    """JSON text with a real newline, not the ``\\n`` escape, inside its strings."""
    return json.dumps(value).replace("\\n", "\n")


def _chunk() -> ProcessedChunk:
    return ProcessedChunk(content="Redis causes speed.", document_id=uuid4(), chunk_index=0)


def _context(chunk: ProcessedChunk) -> PipelineContext:
    context = PipelineContext()
    context.document_id = chunk.document_id
    return context


def _entity(name: str) -> Entity:
    return Entity(
        name=name,
        canonical_name=name.lower(),
        entity_type="CONCEPT",
        source_document_id=uuid4(),
        source_chunk_ids=[uuid4()],
    )


@pytest.mark.asyncio
async def test_entity_extractor_reads_a_literal_newline():
    chunk = _chunk()
    extractor = EntityExtractor()
    extractor.llm = _llm(_raw_newline_json([{"name": "Redis", "description": _TWO_LINES}]))
    entities = await extractor._extract_from_chunk(chunk, _context(chunk))
    assert [e.description for e in entities] == [_TWO_LINES]


@pytest.mark.asyncio
async def test_relationship_extractor_reads_a_literal_newline():
    entities = [_entity("Redis"), _entity("Speed")]
    extractor = RelationshipExtractor()
    extractor.llm = _llm(_raw_newline_json([{"source": "Redis", "target": "Speed", "description": _TWO_LINES}]))
    entity_map = {e.canonical_name: e for e in entities}
    found = await extractor._extract_from_chunk(_chunk(), entities, entity_map)
    assert [r.description for r in found] == [_TWO_LINES]


@pytest.mark.asyncio
async def test_event_extractor_reads_a_literal_newline():
    chunk = _chunk()
    extractor = EventExtractor()
    extractor.llm = _llm(_raw_newline_json([{"name": "Release", "description": _TWO_LINES}]))
    events = await extractor._extract_from_chunk(chunk, {}, _context(chunk))
    assert [e.description for e in events] == [_TWO_LINES]


@pytest.mark.asyncio
async def test_fact_extractor_reads_a_literal_newline():
    chunk = _chunk()
    extractor = FactExtractor(mode="llm")
    raw = {"subject": "Redis", "predicate": "is", "object": "fast", "description": _TWO_LINES}
    extractor.llm = _llm(_raw_newline_json([raw]))
    facts = await extractor._extract_from_chunk(chunk, _context(chunk))
    assert [f.description for f in facts] == [_TWO_LINES]


@pytest.mark.asyncio
async def test_causal_extractor_reads_a_literal_newline():
    chunk = _chunk()
    extractor = CausalRelationshipExtractor(mode="llm")
    raw = {"source_name": "Redis", "target_name": "speed", "confidence": 0.9, "evidence_text": _TWO_LINES}
    extractor.llm = _llm(_raw_newline_json([raw]))
    edges = await extractor._extract_from_chunk(chunk, _context(chunk))
    assert [e.evidence_text for e in edges] == [_TWO_LINES]


@pytest.mark.asyncio
async def test_hierarchical_summarizer_reads_a_literal_newline():
    summarizer = HierarchicalSummarizer()
    summarizer.llm = _llm(_raw_newline_json({"summary": _TWO_LINES}))
    assert await summarizer._generate_parsed("prompt") == {"summary": _TWO_LINES}


@pytest.mark.asyncio
async def test_recursive_summarizer_reads_a_literal_newline():
    summarizer = RecursiveSummarizer()
    summarizer.llm = _llm(_raw_newline_json({"summary": _TWO_LINES}))
    assert await summarizer._generate_and_parse("prompt") == {"summary": _TWO_LINES}


@pytest.mark.parametrize("reply", ["", "[{", "```json\nnot json\n```"])
def test_strict_parse_failure_is_raised_not_empty(reply):
    with pytest.raises(json.JSONDecodeError):
        parse_llm_json_response(reply, strict=True)


def test_broken_fenced_reply_is_not_stored_as_a_summary():
    with pytest.raises(json.JSONDecodeError):
        parse_llm_json_response('```json\n{"summary": \n```', fallback_dict=True)


@pytest.mark.parametrize(
    "parsed, items",
    [
        ([{"name": "a"}], [{"name": "a"}]),
        ([], []),
        ({}, []),
        ({"name": "a"}, [{"name": "a"}]),
        ({"name": [{"name": "a"}]}, [{"name": "a"}]),
        ({"facts": [{"name": "a"}]}, [{"name": "a"}]),
        ({"entities": [], "note": "none"}, []),
    ],
)
def test_reply_items_reads_every_readable_shape(parsed, items):
    assert reply_items(parsed, "name") == items


@pytest.mark.parametrize(
    "parsed",
    [{"error": "no"}, {"name": ""}, {"a": [], "b": []}, {"facts": {"x": []}}, ["Redis"], "text", 3, None],
)
def test_reply_items_rejects_any_other_shape(parsed):
    with pytest.raises(json.JSONDecodeError):
        reply_items(parsed, "name")


def test_reply_items_drops_entries_that_are_not_objects():
    with patch.object(llm_utils, "logger") as log:
        assert reply_items(["model text", {"name": "a"}, 3, None], "name") == [{"name": "a"}]
    assert log.warning.call_args.args[1:] == (3,)


def test_batched_reply_leaves_out_null_and_scalar_chunks():
    reply = json.dumps({"0": None, "1": "none", "2": {"error": "no"}, "3": []})
    assert llm_utils.parse_indexed_batch_response(reply, 4, "name") == {3: []}


_UNREADABLE = json.dumps({"error": "Redis"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extractor_class, extra_args",
    [(EntityExtractor, ()), (RelationshipExtractor, ([], {})), (EventExtractor, ({},))],
)
async def test_extractor_raises_on_a_reply_without_a_list(extractor_class, extra_args):
    chunk = _chunk()
    extractor = extractor_class()
    extractor.llm = _llm(_UNREADABLE)
    last = () if extractor_class is RelationshipExtractor else (_context(chunk),)
    with pytest.raises(json.JSONDecodeError):
        await extractor._extract_from_chunk(chunk, *extra_args, *last)


@pytest.mark.asyncio
async def test_fact_extractor_raises_on_a_reply_without_a_list():
    chunk = _chunk()
    extractor = FactExtractor(mode="llm")
    extractor.llm = _llm(_UNREADABLE)
    with pytest.raises(json.JSONDecodeError):
        await extractor._extract_from_chunk(chunk, _context(chunk))


@pytest.mark.asyncio
async def test_causal_extractor_skips_the_chunk_on_a_reply_without_a_list():
    chunk = _chunk()
    extractor = CausalRelationshipExtractor(mode="llm")
    extractor.llm = _llm(_UNREADABLE)
    with patch.object(causal_module, "logger") as log:
        assert await extractor._extract_from_chunk(chunk, _context(chunk)) == []
    log.error.assert_called_once()
    assert "Redis" not in str(log.error.call_args)


_BARE_ITEMS = [
    (EntityExtractor, {"name": "Redis"}),
    (RelationshipExtractor, {"source": "Redis", "target": "Speed"}),
    (EventExtractor, {"name": "Release"}),
    (FactExtractor, {"subject": "Redis", "predicate": "is", "object": "fast"}),
    (CausalRelationshipExtractor, {"source_name": "Redis", "target_name": "speed", "confidence": 0.9}),
]


def _batch_arguments(extractor_class, chunks: list) -> tuple:
    if extractor_class is RelationshipExtractor:
        entities = [_entity("Redis"), _entity("Speed")]
        return chunks, entities, {e.canonical_name: e for e in entities}
    if extractor_class is EventExtractor:
        return chunks, {}, _context(chunks[0])
    return chunks, _context(chunks[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("extractor_class, item", _BARE_ITEMS)
async def test_batched_run_reads_a_bare_item_without_a_second_call(monkeypatch, extractor_class, item):
    monkeypatch.setattr(llm_utils.config, "cognifier_multichunk_batching", True)
    extractor = extractor_class()
    extractor.llm = _llm(json.dumps({"0": item, "1": []}))
    found = await extractor._process_batch(*_batch_arguments(extractor_class, [_chunk(), _chunk()]))
    assert len(found) == 1
    assert extractor.llm.chat.await_count == 1


class _TwoChunks:
    async def process(self, input_data, context):
        for index in range(2):
            yield ProcessedChunk(content="Redis.", document_id=context.document_id, chunk_index=index)


class _RecordingLoader:
    def __init__(self) -> None:
        self.loaded: list = []

    async def load(self, context: PipelineContext) -> None:
        self.loaded.append(context)


@pytest.mark.asyncio
async def test_one_unreadable_chunk_fails_the_run_and_nothing_is_stored(monkeypatch):
    """Today's rule: the run records the error and the load stage does not run."""
    monkeypatch.setattr(llm_utils.config, "cognifier_multichunk_batching", False)
    extractor = EntityExtractor(mode="llm")
    good = SimpleNamespace(content='[{"name": "Redis"}]', error=None, metadata={})
    bad = SimpleNamespace(content=_UNREADABLE, error=None, metadata={})
    extractor.llm = SimpleNamespace(chat=AsyncMock(side_effect=[good, bad]))
    loader = _RecordingLoader()
    tasks = {"extract": _TwoChunks, "cognify": lambda: extractor, "load": lambda: loader}
    monkeypatch.setattr(TaskRegistry, "get_task", lambda stage, name: tasks[stage])
    context = PipelineContext()
    context.document_id = uuid4()

    runner = PipelineRunner({stage: [{"task": stage}] for stage in tasks})
    result = await runner.run(None, context)

    assert len(result.errors) == 1
    assert loader.loaded == []
    assert extractor.llm.chat.await_count == 2
