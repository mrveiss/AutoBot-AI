# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for atomic fact extraction, run against a mock LLM service (#15043)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from agents.knowledge_extraction_agent import KnowledgeExtractionAgent
from models.atomic_fact import AtomicFact, FactType, TemporalType
from tests.fixtures.mocks import MockLLMService

_TECHNICAL = """
AutoBot is an intelligent automation platform built with Python.
It uses Redis for caching and memory management. The system currently
supports multiple LLM providers.
"""

_MIXED_TEMPORAL = """
Python was created by Guido van Rossum in 1991. It is currently
the most popular programming language for data science.
OpenAI will release a new model next year.
"""

_OPINION = """
I think AutoBot is the best automation platform available.
Python is a programming language.
"""

_CLEAR = "AutoBot uses Python programming language. Redis is a caching system."
_AMBIGUOUS = "Someone mentioned that something might work somehow."
_CHUNKS = [
    {"text": "AutoBot is a platform with semantic chunking for better knowledge processing.", "id": "chunk_1"},
    {"text": "The system supports Redis caching and ChromaDB vector storage.", "id": "chunk_2"},
]


def _fact(subject, predicate, obj, confidence=0.9, fact_type="FACT", temporal_type="STATIC") -> dict:
    return {
        "subject": subject,
        "predicate": predicate,
        "object": obj,
        "fact_type": fact_type,
        "temporal_type": temporal_type,
        "confidence": confidence,
    }


def _reply(*facts: dict) -> str:
    return json.dumps({"facts": list(facts)})


# Each key is a phrase that only its own content puts into the prompt.
_REPLIES = {
    "intelligent automation platform built with python": _reply(
        _fact("AutoBot", "is", "an intelligent automation platform built with Python"),
        _fact("The system", "uses", "Redis for caching"),
    ),
    "guido van rossum": _reply(
        _fact("Python", "was created by", "Guido van Rossum"),
        _fact("Python", "is", "the most popular language", temporal_type="DYNAMIC"),
        _fact("Data science", "currently relies on", "Python", 0.85, temporal_type="DYNAMIC"),
        _fact("OpenAI", "will release", "a new model", 0.7, fact_type="PREDICTION"),
    ),
    "i think autobot": _reply(
        _fact("AutoBot", "is", "the best automation platform", fact_type="OPINION"),
        _fact("Python", "is", "a programming language"),
    ),
    "autobot uses python programming language": _reply(_fact("AutoBot", "uses", "Python", 0.95)),
    "something might work somehow": _reply(_fact("Something", "might", "work", 0.65)),
    "semantic chunking for better": _reply(_fact("AutoBot", "has", "semantic chunking")),
    "supports redis caching and chromadb": _reply(_fact("The system", "supports", "Redis caching")),
}


def _manual_fact(subject, obj, valid_from) -> AtomicFact:
    return AtomicFact(
        subject=subject,
        predicate="version is",
        object=obj,
        fact_type=FactType.FACT,
        temporal_type=TemporalType.DYNAMIC,
        confidence=0.9,
        source="test",
        extraction_method="manual",
        valid_from=valid_from,
    )


class TestAtomicFactsExtraction:
    """Extraction, classification and filtering of atomic facts."""

    def setup_method(self):
        self.extraction_agent = KnowledgeExtractionAgent(llm_interface=MockLLMService(_REPLIES))

    async def _extract(self, content: str):
        return await self.extraction_agent.extract_facts_from_text(content=content, source="test")

    async def test_basic_fact_extraction(self):
        result = await self._extract(_TECHNICAL)

        assert result.total_facts == 2
        assert result.average_confidence > 0.0
        for fact in result.facts:
            assert isinstance(fact, AtomicFact)
            assert fact.subject and fact.predicate and fact.object
            assert fact.source == "test"

    async def test_temporal_classification(self):
        result = await self._extract(_MIXED_TEMPORAL)

        assert len(result.temporal_type_distribution) > 1
        assert len(result.facts_by_temporal_type(TemporalType.STATIC)) == 1
        assert len(result.facts_by_temporal_type(TemporalType.DYNAMIC)) == 2
        # Confidence below 0.8: the agent classifies it itself.
        assert [f.subject for f in result.facts_by_temporal_type(TemporalType.TEMPORAL_BOUND)] == ["OpenAI"]

    async def test_fact_type_classification(self):
        result = await self._extract(_OPINION)

        assert [f.subject for f in result.facts_by_type(FactType.OPINION)] == ["AutoBot"]
        assert [f.subject for f in result.facts_by_type(FactType.FACT)] == ["Python"]

    async def test_entity_extraction(self):
        result = await self._extract(_TECHNICAL)

        entities = {entity for fact in result.facts for entity in fact.entities}
        # The mock names no entities: these come from the agent's own extraction.
        assert {"AutoBot", "Python", "Redis"} <= entities

    async def test_confidence_scoring(self):
        clear = await self._extract(_CLEAR)
        ambiguous = await self._extract(_AMBIGUOUS)

        assert ambiguous.total_facts == 1
        assert clear.average_confidence > ambiguous.average_confidence

    async def test_chunk_based_extraction(self):
        result = await self.extraction_agent.extract_facts_from_chunks(chunks=_CHUNKS, source="test_chunks")

        assert result.total_facts == 2
        assert result.extraction_metadata["successful_chunks"] == 2
        assert {f.chunk_id for f in result.facts} == {"chunk_1", "chunk_2"}

    async def test_fact_filtering(self):
        facts = (await self._extract(_MIXED_TEMPORAL)).facts
        keep = self.extraction_agent.filter_facts

        assert len(facts) == 4
        assert len(keep(facts, fact_types=[FactType.FACT])) == 3
        assert len(keep(facts, temporal_types=[TemporalType.DYNAMIC])) == 2
        assert len(keep(facts, min_confidence=0.8)) == 3
        assert len(keep(facts, fact_types=[FactType.PREDICTION], min_confidence=0.8)) == 0

    async def test_fact_contradiction_detection(self):
        now = datetime.now(tz=timezone.utc)
        old = _manual_fact("AutoBot", "1.0", now - timedelta(days=1))
        new = _manual_fact("AutoBot", "2.0", now)

        assert old.is_contradictory_to(new)
        assert old.should_invalidate(new)
        assert not old.is_contradictory_to(_manual_fact("Python", "3", now))


_NOTHING_KEPT = ("_convert_raw_facts", ([], 0))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "broken_step,answer,test_name",
    [
        (*_NOTHING_KEPT, "test_basic_fact_extraction"),
        (*_NOTHING_KEPT, "test_temporal_classification"),
        (*_NOTHING_KEPT, "test_fact_type_classification"),
        (*_NOTHING_KEPT, "test_entity_extraction"),
        (*_NOTHING_KEPT, "test_confidence_scoring"),
        (*_NOTHING_KEPT, "test_chunk_based_extraction"),
        (*_NOTHING_KEPT, "test_fact_filtering"),
        ("_classify_temporal_type", TemporalType.STATIC, "test_temporal_classification"),
        ("_extract_entities", [], "test_entity_extraction"),
    ],
)
async def test_a_broken_extraction_turns_the_test_red(monkeypatch, broken_step, answer, test_name) -> None:
    """The mutation proof of #15043: each test above notices when the step it names stops working."""
    monkeypatch.setattr(KnowledgeExtractionAgent, broken_step, lambda self, *args, **kwargs: answer)
    suite = TestAtomicFactsExtraction()
    suite.setup_method()

    with pytest.raises(AssertionError):
        await getattr(suite, test_name)()
