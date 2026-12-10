# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for cognifier _parse_llm_response and conversion logic.

Issue #1075: Test coverage for knowledge pipeline cognifiers.
"""

import contextlib
import json
import sys
from datetime import datetime, timezone
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest


@contextlib.contextmanager
def _stubbed_import_modules():
    """Install lightweight ``sys.modules`` stubs only while importing cognifiers.

    ``llm_shared`` and ``autobot_shared.redis_client`` pull heavy runtime deps at
    import time, so they are stubbed before the cognifier modules load.  These stubs
    previously lived at module top level and leaked process-wide — when this file was
    collected in the same pytest run as ``services/chat_knowledge_service_test.py`` the
    leaked ``autobot_shared.redis_client`` stub lacked ``get_async_redis_client`` and
    broke that module's import (#10879).  Scope them to the import window and restore
    whatever the parent conftest installed on exit.

    Only the ``autobot_shared.redis_client`` submodule is stubbed — never the
    ``autobot_shared`` package itself — so sibling imports like
    ``autobot_shared.logging_manager`` keep resolving through the real package.
    """
    saved = {name: sys.modules.get(name) for name in ("llm_shared", "autobot_shared.redis_client")}

    _mock_llm = ModuleType("llm_shared")
    _mock_llm.LLMInterface = MagicMock
    sys.modules["llm_shared"] = _mock_llm

    _mock_redis_mod = ModuleType("autobot_shared.redis_client")
    _mock_redis_mod.get_redis_client = MagicMock()

    async def _get_async_redis_client_stub(*_a, **_k):
        return None

    _mock_redis_mod.get_async_redis_client = _get_async_redis_client_stub
    sys.modules["autobot_shared.redis_client"] = _mock_redis_mod

    try:
        yield
    finally:
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


with _stubbed_import_modules():
    from knowledge.pipeline.cognifiers.entity_extractor import EntityExtractor
    from knowledge.pipeline.cognifiers.event_extractor import EventExtractor
    from knowledge.pipeline.cognifiers.relationship_extractor import (
        SYMMETRIC_RELATIONS,
        RelationshipExtractor,
    )
    from knowledge.pipeline.cognifiers.summarizer import (
        HierarchicalSummarizer,
    )
    from knowledge.pipeline.models.chunk import ProcessedChunk
    from knowledge.pipeline.models.entity import Entity

# --- Fixtures ---


@pytest.fixture
def entity_extractor():
    return EntityExtractor(batch_size=5)


@pytest.fixture
def relationship_extractor():
    return RelationshipExtractor(batch_size=5)


@pytest.fixture
def event_extractor():
    return EventExtractor(batch_size=5)


@pytest.fixture
def summarizer():
    return HierarchicalSummarizer()


@pytest.fixture
def sample_chunk():
    return ProcessedChunk(
        content="Python is used by Google.",
        document_id=uuid4(),
        chunk_index=0,
    )


@pytest.fixture
def sample_entity():
    doc_id = uuid4()
    return Entity(
        name="Python",
        canonical_name="python",
        entity_type="TECHNOLOGY",
        source_document_id=doc_id,
        source_chunk_ids=[uuid4()],
    )


# --- EntityExtractor Tests ---


class TestEntityExtractorParsing:
    """Tests for EntityExtractor._parse_llm_response."""

    def test_parse_json_array(self, entity_extractor):
        raw = json.dumps([{"name": "Python", "type": "TECHNOLOGY"}])
        result = entity_extractor._parse_llm_response(raw)
        assert len(result) == 1
        assert result[0]["name"] == "Python"

    def test_parse_json_code_block(self, entity_extractor):
        raw = '```json\n[{"name": "Go"}]\n```'
        result = entity_extractor._parse_llm_response(raw)
        assert len(result) == 1
        assert result[0]["name"] == "Go"

    def test_parse_generic_code_block(self, entity_extractor):
        raw = '```\n[{"name": "Rust"}]\n```'
        result = entity_extractor._parse_llm_response(raw)
        assert len(result) == 1
        assert result[0]["name"] == "Rust"

    def test_parse_invalid_json(self, entity_extractor):
        result = entity_extractor._parse_llm_response("not json at all")
        assert result == []

    def test_parse_empty_array(self, entity_extractor):
        result = entity_extractor._parse_llm_response("[]")
        assert result == []


class TestEntityExtractorConversion:
    """Tests for EntityExtractor._convert_to_entities."""

    def test_valid_entity_conversion(self, entity_extractor, sample_chunk):
        raw = [
            {
                "name": "Python",
                "type": "TECHNOLOGY",
                "description": "A language",
                "confidence": 0.9,
            }
        ]
        entities = entity_extractor._convert_to_entities(raw, sample_chunk, sample_chunk.document_id)
        assert len(entities) == 1
        assert entities[0].name == "Python"
        assert entities[0].entity_type == "TECHNOLOGY"
        assert entities[0].confidence == 0.9

    def test_invalid_type_defaults_concept(self, entity_extractor, sample_chunk):
        raw = [{"name": "X", "type": "INVALID_TYPE"}]
        entities = entity_extractor._convert_to_entities(raw, sample_chunk, sample_chunk.document_id)
        assert len(entities) == 1
        assert entities[0].entity_type == "CONCEPT"

    def test_missing_name_skipped(self, entity_extractor, sample_chunk):
        raw = [{"type": "PERSON"}]
        entities = entity_extractor._convert_to_entities(raw, sample_chunk, sample_chunk.document_id)
        assert len(entities) == 0

    def test_default_confidence(self, entity_extractor, sample_chunk):
        raw = [{"name": "Test"}]
        entities = entity_extractor._convert_to_entities(raw, sample_chunk, sample_chunk.document_id)
        assert len(entities) == 1
        assert entities[0].confidence == 0.8


class TestEntityExtractorMerge:
    """Tests for EntityExtractor._merge_entities."""

    def test_merge_duplicates(self, entity_extractor):
        doc_id = uuid4()
        e1 = Entity(
            name="Python",
            canonical_name="python",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
            source_chunk_ids=[uuid4()],
        )
        e2 = Entity(
            name="Python",
            canonical_name="python",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
            source_chunk_ids=[uuid4()],
        )
        merged = entity_extractor._merge_entities([e1, e2])
        assert len(merged) == 1
        assert len(merged[0].source_chunk_ids) == 2
        assert merged[0].extraction_count == 2

    def test_no_merge_different_names(self, entity_extractor):
        doc_id = uuid4()
        e1 = Entity(
            name="Python",
            canonical_name="python",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
        )
        e2 = Entity(
            name="Go",
            canonical_name="go",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
        )
        merged = entity_extractor._merge_entities([e1, e2])
        assert len(merged) == 2

    def test_confidence_increases_on_merge(self, entity_extractor):
        doc_id = uuid4()
        e1 = Entity(
            name="X",
            canonical_name="x",
            entity_type="CONCEPT",
            source_document_id=doc_id,
            confidence=0.8,
        )
        e2 = Entity(
            name="X",
            canonical_name="x",
            entity_type="CONCEPT",
            source_document_id=doc_id,
            confidence=0.8,
        )
        merged = entity_extractor._merge_entities([e1, e2])
        assert merged[0].confidence == 0.9

    def test_confidence_capped_at_1(self, entity_extractor):
        doc_id = uuid4()
        entities = [
            Entity(
                name="X",
                canonical_name="x",
                entity_type="CONCEPT",
                source_document_id=doc_id,
                confidence=0.95,
            )
            for _ in range(5)
        ]
        merged = entity_extractor._merge_entities(entities)
        assert merged[0].confidence <= 1.0


class TestEntityExtractorNormalize:
    """Tests for EntityExtractor._normalize_name."""

    def test_lowercase(self, entity_extractor):
        assert entity_extractor._normalize_name("Python") == "python"

    def test_strip_whitespace(self, entity_extractor):
        assert entity_extractor._normalize_name("  Go  ") == "go"


# --- RelationshipExtractor Tests ---


class TestRelationshipExtractorParsing:
    """Tests for RelationshipExtractor._parse_llm_response."""

    def test_parse_valid_json(self, relationship_extractor):
        raw = json.dumps([{"source": "A", "target": "B", "type": "USES"}])
        result = relationship_extractor._parse_llm_response(raw)
        assert len(result) == 1
        assert result[0]["source"] == "A"

    def test_parse_code_block(self, relationship_extractor):
        raw = '```json\n[{"source": "X", "target": "Y"}]\n```'
        result = relationship_extractor._parse_llm_response(raw)
        assert len(result) == 1

    def test_parse_invalid(self, relationship_extractor):
        result = relationship_extractor._parse_llm_response("bad data")
        assert result == []


class TestRelationshipExtractorConversion:
    """Tests for RelationshipExtractor._convert_to_relationships."""

    def test_valid_conversion(self, relationship_extractor, sample_chunk):
        doc_id = uuid4()
        entity_a = Entity(
            name="FastAPI",
            canonical_name="fastapi",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
        )
        entity_b = Entity(
            name="Python",
            canonical_name="python",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
        )
        entity_map = {"fastapi": entity_a, "python": entity_b}

        raw = [
            {
                "source": "FastAPI",
                "target": "Python",
                "type": "DEPENDS_ON",
                "confidence": 0.9,
            }
        ]
        rels = relationship_extractor._convert_to_relationships(raw, sample_chunk, entity_map)
        assert len(rels) == 1
        assert rels[0].relationship_type == "DEPENDS_ON"
        assert rels[0].source_entity_id == entity_a.id

    def test_unknown_entity_skipped(self, relationship_extractor, sample_chunk):
        raw = [{"source": "Unknown", "target": "Also Unknown", "type": "USES"}]
        rels = relationship_extractor._convert_to_relationships(raw, sample_chunk, {})
        assert len(rels) == 0

    def test_invalid_type_defaults(self, relationship_extractor, sample_chunk):
        doc_id = uuid4()
        e = Entity(
            name="A",
            canonical_name="a",
            entity_type="CONCEPT",
            source_document_id=doc_id,
        )
        entity_map = {"a": e, "b": e}
        raw = [{"source": "A", "target": "B", "type": "MADE_UP"}]
        rels = relationship_extractor._convert_to_relationships(raw, sample_chunk, entity_map)
        assert len(rels) == 1
        assert rels[0].relationship_type == "RELATES_TO"

    def test_symmetric_relation_is_bidirectional(self, relationship_extractor, sample_chunk):
        doc_id = uuid4()
        e = Entity(
            name="A",
            canonical_name="a",
            entity_type="CONCEPT",
            source_document_id=doc_id,
        )
        entity_map = {"a": e, "b": e}
        raw = [{"source": "A", "target": "B", "type": "SIMILAR_TO"}]
        rels = relationship_extractor._convert_to_relationships(raw, sample_chunk, entity_map)
        assert rels[0].bidirectional is True


class TestSymmetricRelations:
    """Tests for SYMMETRIC_RELATIONS constant."""

    def test_contains_expected_types(self):
        assert "SIMILAR_TO" in SYMMETRIC_RELATIONS
        assert "RELATES_TO" in SYMMETRIC_RELATIONS
        assert "CONTRASTS_WITH" in SYMMETRIC_RELATIONS

    def test_non_symmetric_not_included(self):
        assert "CAUSES" not in SYMMETRIC_RELATIONS
        assert "DEPENDS_ON" not in SYMMETRIC_RELATIONS


# --- EventExtractor Tests ---


class TestEventExtractorParsing:
    """Tests for EventExtractor._parse_llm_response."""

    def test_parse_valid_json(self, event_extractor):
        raw = json.dumps([{"name": "Launch", "temporal_expression": "2024-01-15"}])
        result = event_extractor._parse_llm_response(raw)
        assert len(result) == 1
        assert result[0]["name"] == "Launch"

    def test_parse_code_block(self, event_extractor):
        raw = '```json\n[{"name": "Event"}]\n```'
        result = event_extractor._parse_llm_response(raw)
        assert len(result) == 1

    def test_parse_invalid(self, event_extractor):
        result = event_extractor._parse_llm_response("garbage")
        assert result == []


class TestEventExtractorTemporal:
    """Tests for EventExtractor._parse_temporal."""

    def test_iso_date(self, event_extractor):
        result = event_extractor._parse_temporal("2024-01-15")
        assert result == datetime(2024, 1, 15)

    def test_today(self, event_extractor):
        result = event_extractor._parse_temporal("today")
        assert result is not None
        assert result.date() == datetime.now(tz=timezone.utc).date()

    def test_yesterday(self, event_extractor):
        result = event_extractor._parse_temporal("yesterday")
        assert result is not None

    def test_empty_expression(self, event_extractor):
        result = event_extractor._parse_temporal("")
        assert result is None

    def test_unparseable(self, event_extractor):
        result = event_extractor._parse_temporal("next quarter")
        assert result is None

    def test_invalid_iso_date(self, event_extractor):
        result = event_extractor._parse_temporal("2024-13-40")
        assert result is None


class TestEventExtractorConversion:
    """Tests for EventExtractor._convert_to_events."""

    def test_valid_event(self, event_extractor, sample_chunk):
        from knowledge.pipeline.base import PipelineContext

        ctx = PipelineContext()
        ctx.document_id = sample_chunk.document_id
        raw = [
            {
                "name": "Launch",
                "description": "Product launch",
                "temporal_expression": "2024-06-01",
                "temporal_type": "point",
                "event_type": "milestone",
                "confidence": 0.95,
            }
        ]
        events = event_extractor._convert_to_events(raw, sample_chunk, {}, ctx)
        assert len(events) == 1
        assert events[0].name == "Launch"
        assert events[0].event_type == "milestone"
        assert events[0].timestamp == datetime(2024, 6, 1)

    def test_invalid_temporal_type_defaults(self, event_extractor, sample_chunk):
        from knowledge.pipeline.base import PipelineContext

        ctx = PipelineContext()
        ctx.document_id = sample_chunk.document_id
        raw = [{"name": "X", "temporal_type": "INVALID"}]
        events = event_extractor._convert_to_events(raw, sample_chunk, {}, ctx)
        assert len(events) == 1
        assert events[0].temporal_type == "point"

    def test_invalid_event_type_defaults(self, event_extractor, sample_chunk):
        from knowledge.pipeline.base import PipelineContext

        ctx = PipelineContext()
        ctx.document_id = sample_chunk.document_id
        raw = [{"name": "X", "event_type": "MADE_UP"}]
        events = event_extractor._convert_to_events(raw, sample_chunk, {}, ctx)
        assert len(events) == 1
        assert events[0].event_type == "occurrence"

    def test_participants_resolved(self, event_extractor, sample_chunk):
        from knowledge.pipeline.base import PipelineContext

        ctx = PipelineContext()
        ctx.document_id = sample_chunk.document_id
        doc_id = uuid4()
        entity = Entity(
            name="Alice",
            canonical_name="alice",
            entity_type="PERSON",
            source_document_id=doc_id,
        )
        entity_map = {"alice": entity}
        raw = [{"name": "Meeting", "participants": ["Alice", "Unknown"]}]
        events = event_extractor._convert_to_events(raw, sample_chunk, entity_map, ctx)
        assert len(events) == 1
        assert entity.id in events[0].participants


# --- Summarizer Tests ---


class TestSummarizerParsing:
    """Tests for HierarchicalSummarizer._parse_llm_response."""

    def test_parse_valid_json(self, summarizer):
        raw = json.dumps({"summary": "Key points", "key_topics": ["AI"], "key_entities": []})
        result = summarizer._parse_llm_response(raw)
        assert result["summary"] == "Key points"
        assert "AI" in result["key_topics"]

    def test_parse_code_block(self, summarizer):
        raw = '```json\n{"summary": "Test"}\n```'
        result = summarizer._parse_llm_response(raw)
        assert result["summary"] == "Test"

    def test_parse_plain_text_fallback(self, summarizer):
        result = summarizer._parse_llm_response("Just a plain summary.")
        assert result["summary"] == "Just a plain summary."
        assert result["key_topics"] == []

    def test_parse_empty(self, summarizer):
        result = summarizer._parse_llm_response("")
        assert result["summary"] == ""


class TestSummarizerGrouping:
    """Tests for HierarchicalSummarizer._group_into_sections."""

    def test_even_groups(self, summarizer):
        summarizer.section_size = 2
        chunks = [ProcessedChunk(content=f"Chunk {i}", document_id=uuid4(), chunk_index=i) for i in range(4)]
        sections = summarizer._group_into_sections(chunks)
        assert len(sections) == 2
        assert len(sections[0]) == 2

    def test_uneven_groups(self, summarizer):
        summarizer.section_size = 3
        chunks = [ProcessedChunk(content=f"Chunk {i}", document_id=uuid4(), chunk_index=i) for i in range(5)]
        sections = summarizer._group_into_sections(chunks)
        assert len(sections) == 2
        assert len(sections[0]) == 3
        assert len(sections[1]) == 2

    def test_empty_chunks(self, summarizer):
        sections = summarizer._group_into_sections([])
        assert sections == []


class TestSummarizerEntityResolution:
    """Tests for HierarchicalSummarizer._resolve_entity_ids."""

    def test_resolves_known_entities(self, summarizer):
        doc_id = uuid4()
        entity = Entity(
            name="Redis",
            canonical_name="redis",
            entity_type="TECHNOLOGY",
            source_document_id=doc_id,
        )
        entity_map = {"redis": entity}
        ids = summarizer._resolve_entity_ids(["Redis"], entity_map)
        assert entity.id in ids

    def test_ignores_unknown_entities(self, summarizer):
        ids = summarizer._resolve_entity_ids(["Unknown"], {})
        assert ids == []

    def test_empty_list(self, summarizer):
        ids = summarizer._resolve_entity_ids([], {})
        assert ids == []


# ---------------------------------------------------------------------------
# Issue #1498: ContextGeneratorCognifier tests
# ---------------------------------------------------------------------------


def _make_context(n_chunks=2, doc_id=None):
    from knowledge.pipeline.base import PipelineContext
    from knowledge.pipeline.models.chunk import ProcessedChunk

    document_id = doc_id or uuid4()
    ctx = PipelineContext()
    ctx.document_id = document_id
    for i in range(n_chunks):
        chunk = ProcessedChunk(
            content=f"chunk text {i}",
            document_id=document_id,
            chunk_index=i,
            metadata={},
        )
        ctx.chunks.append(chunk)
    return ctx


class TestContextGeneratorDisabled:
    """ContextGeneratorCognifier is a no-op when CONTEXT_ENABLED=false."""

    @pytest.mark.asyncio
    async def test_returns_context_unchanged(self):
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        cog = ContextGeneratorCognifier()
        ctx = _make_context()
        original_contents = [c.content for c in ctx.chunks]
        result = await cog.process(ctx)
        assert [c.content for c in result.chunks] == original_contents

    @pytest.mark.asyncio
    async def test_empty_chunks_returns_early(self):
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        cog = ContextGeneratorCognifier()
        ctx = _make_context(n_chunks=0)
        result = await cog.process(ctx)
        assert result.chunks == []


# config.context_enabled is a bool read once at import from CONTEXT_ENABLED;
# patch the attribute on the singleton (env-patching is too late for the
# already-imported config) so is_enabled() sees the flag (#10644).
@patch("knowledge.pipeline.cognifiers.context_generator.config.context_enabled", True)
class TestContextGeneratorEnabled:
    """ContextGeneratorCognifier enriches chunks when CONTEXT_ENABLED=true.

    Patches is_enabled() directly so the config singleton doesn't need reload.
    """

    def _mock_redis(self, cached=None):
        mock_r = MagicMock()
        mock_r.get.return_value = cached
        mock_r.setex.return_value = True
        return mock_r

    def _mock_llm_response(self, text):
        resp = MagicMock(error=None)  # a successful LLMResponse carries no error (#21917)
        resp.content = text
        return resp

    @pytest.mark.asyncio
    @patch("knowledge.pipeline.cognifiers.context_generator.get_redis_client")
    async def test_enriches_chunks(self, mock_get_redis):
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        mock_get_redis.return_value = self._mock_redis()
        cog = ContextGeneratorCognifier()
        cog.llm = MagicMock()
        summary_resp = self._mock_llm_response("Doc summary.")
        chunk_resp = self._mock_llm_response("Chunk context.")
        cog.llm.chat = AsyncMock(side_effect=[summary_resp, chunk_resp, chunk_resp])

        ctx = _make_context(n_chunks=2)
        result = await cog.process(ctx)

        for chunk in result.chunks:
            assert chunk.metadata["has_context"] is True
            assert chunk.metadata["contextual_text"] == "Chunk context."
            assert "original_chunk" in chunk.metadata
            assert "context_model" in chunk.metadata
            assert "context_generated_at" in chunk.metadata

    @pytest.mark.asyncio
    @patch("knowledge.pipeline.cognifiers.context_generator.get_redis_client")
    async def test_cache_hit_skips_summary_llm_call(self, mock_get_redis):
        cached_payload = json.dumps({"summary": "cached summary", "model": "llama3.2:1b"})
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        mock_get_redis.return_value = self._mock_redis(cached=cached_payload)
        cog = ContextGeneratorCognifier()
        cog.llm = MagicMock()
        chunk_resp = self._mock_llm_response("ctx")
        cog.llm.chat = AsyncMock(return_value=chunk_resp)

        ctx = _make_context(n_chunks=2)
        await cog.process(ctx)

        assert cog.llm.chat.call_count == 2

    @pytest.mark.asyncio
    @patch("knowledge.pipeline.cognifiers.context_generator.get_redis_client")
    async def test_llm_failure_sets_has_context_false(self, mock_get_redis):
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        mock_get_redis.return_value = self._mock_redis()
        cog = ContextGeneratorCognifier()
        cog.llm = MagicMock()
        cog.llm.chat = AsyncMock(side_effect=RuntimeError("LLM down"))

        ctx = _make_context(n_chunks=1)
        result = await cog.process(ctx)

        assert result.chunks[0].metadata["has_context"] is False
        assert result.chunks[0].metadata["contextual_text"] == ""

    @pytest.mark.asyncio
    @patch("knowledge.pipeline.cognifiers.context_generator.get_redis_client")
    async def test_enriched_content_format(self, mock_get_redis):
        from knowledge.pipeline.cognifiers.context_generator import (
            ContextGeneratorCognifier,
        )

        mock_get_redis.return_value = self._mock_redis()
        cog = ContextGeneratorCognifier()
        cog.llm = MagicMock()
        cog.llm.chat = AsyncMock(
            side_effect=[
                self._mock_llm_response("doc summary"),
                self._mock_llm_response("ctx sentence"),
            ]
        )

        ctx = _make_context(n_chunks=1)
        ctx.chunks[0].content
        result = await cog.process(ctx)

        assert result.chunks[0].content == "ctx sentence\n\nchunk text 0"


# ---------------------------------------------------------------------------
# Issue #10645: cognifier fails loud on prompt-format / total-extraction failure
# ---------------------------------------------------------------------------


class TestEntityExtractorFailLoud:
    """EntityExtractor raises CognifyError on total-extraction failure (#10645).

    A broken prompt or total LLM outage must not silently return an empty graph.
    """

    @pytest.mark.asyncio
    async def test_all_chunks_fail_raises_cognify_error(self, entity_extractor):
        """All chunks returning [] triggers CognifyError, not a silent empty list."""
        from knowledge.pipeline.base import CognifyError, PipelineContext

        # Simulate LLM always failing transiently — each chunk returns []
        entity_extractor.llm = MagicMock()
        entity_extractor.llm.chat = AsyncMock(side_effect=RuntimeError("network error"))

        ctx = PipelineContext()
        ctx.document_id = uuid4()
        ctx.chunks = [
            ProcessedChunk(content="chunk A", document_id=ctx.document_id, chunk_index=0),
            ProcessedChunk(content="chunk B", document_id=ctx.document_id, chunk_index=1),
        ]

        with pytest.raises(CognifyError, match="0 entities"):
            await entity_extractor.process(ctx)

    @pytest.mark.asyncio
    async def test_malformed_prompt_missing_key_propagates(self, entity_extractor):
        """A KeyError from prompt .format() propagates rather than being swallowed (#10645)."""
        import knowledge.pipeline.cognifiers.entity_extractor as ee_mod
        from knowledge.pipeline.base import PipelineContext

        original_prompt = ee_mod.ENTITY_EXTRACTION_PROMPT
        # Inject a broken prompt that references a missing key
        ee_mod.ENTITY_EXTRACTION_PROMPT = "Missing: {nonexistent_key}\nText: {text}"
        try:
            chunk = ProcessedChunk(content="some text", document_id=uuid4(), chunk_index=0)
            ctx = PipelineContext()
            ctx.document_id = chunk.document_id
            # KeyError from .format() must propagate, not be caught silently
            with pytest.raises(KeyError):
                await entity_extractor._extract_from_chunk(chunk, ctx)
        finally:
            ee_mod.ENTITY_EXTRACTION_PROMPT = original_prompt

    @pytest.mark.asyncio
    async def test_parse_error_propagates_from_extract_from_chunk(self, entity_extractor):
        """A malformed (non-JSON) LLM response raises JSONDecodeError via strict=True (#10645)."""
        import json

        from knowledge.pipeline.base import PipelineContext

        resp = MagicMock(error=None)  # a successful LLMResponse carries no error (#21917)
        resp.content = "not valid json at all {{"
        entity_extractor.llm = MagicMock()
        entity_extractor.llm.chat = AsyncMock(return_value=resp)

        chunk = ProcessedChunk(content="test text", document_id=uuid4(), chunk_index=0)
        ctx = PipelineContext()
        ctx.document_id = chunk.document_id

        with pytest.raises(json.JSONDecodeError):
            await entity_extractor._extract_from_chunk(chunk, ctx)

    @pytest.mark.asyncio
    async def test_partial_chunk_failure_does_not_raise(self, entity_extractor):
        """Only SOME chunks failing (transient) is OK as long as total is non-zero."""
        from knowledge.pipeline.base import PipelineContext

        good_resp = MagicMock(error=None)  # a successful LLMResponse carries no error (#21917)
        good_resp.content = '[{"name": "Python", "type": "TECHNOLOGY", "confidence": 0.9}]'
        bad_exc = RuntimeError("timeout")
        entity_extractor.llm = MagicMock()
        entity_extractor.llm.chat = AsyncMock(side_effect=[bad_exc, good_resp])

        ctx = PipelineContext()
        ctx.document_id = uuid4()
        ctx.chunks = [
            ProcessedChunk(content="chunk A", document_id=ctx.document_id, chunk_index=0),
            ProcessedChunk(content="chunk B", document_id=ctx.document_id, chunk_index=1),
        ]
        # Should complete without raising — partial failure is recoverable
        result = await entity_extractor.process(ctx)
        assert len(result.entities) >= 1
