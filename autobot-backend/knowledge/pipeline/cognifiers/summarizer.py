# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hierarchical Summarizer Cognifier - Generate multi-level summaries.

Issue #759: Knowledge Pipeline Foundation - Extract, Cognify, Load (ECL).
Issue #2027: RAPTOR recursive clustering for multi-level retrieval.
"""

from typing import Dict, List, Tuple
from uuid import UUID

import numpy as np

from autobot_shared.logging_manager import get_logger
from knowledge.pipeline.base import BaseCognifier, PipelineContext
from knowledge.pipeline.cognifiers.llm_utils import (
    build_entity_map,
    parse_llm_json_response,
)
from knowledge.pipeline.models.chunk import ProcessedChunk
from knowledge.pipeline.models.entity import Entity
from knowledge.pipeline.models.summary import Summary, SummaryLevel
from knowledge.pipeline.registry import TaskRegistry
from llm_shared.admission import AdmissionPriority
from llm_shared.response_failure import response_failed
from llm_shared.types import LLMType
from services.llm_service import get_llm_service

logger = get_logger(__name__)


SUMMARY_PROMPT = """Summarize the following text in {max_words} words or less.

Include:
- key_topics: List of 3-5 main topics
- key_entities: List of entity names mentioned
- summary: The summary text

Return JSON: {{"summary": "...", "key_topics": [...], "key_entities": [...]}}

Text:
{text}
"""


def resolve_entity_ids(entity_names: List[str], entity_map: Dict[str, Entity]) -> List[UUID]:
    """Resolve entity names to IDs; a name with no entity is left out."""
    ids = []
    for name in entity_names:
        entity = entity_map.get(name.lower())
        if entity:
            ids.append(entity.id)
    return ids


@TaskRegistry.register_cognifier("summarize")
class HierarchicalSummarizer(BaseCognifier):
    """Generate hierarchical summaries at multiple levels."""

    def __init__(
        self,
        chunk_max_words: int = 50,
        section_max_words: int = 150,
        document_max_words: int = 300,
        section_size: int = 5,
        cluster_size_range: Tuple[int, int] = (3, 10),
    ) -> None:
        """
        Initialize hierarchical summarizer.

        Args:
            chunk_max_words: Max words for chunk-level summaries
            section_max_words: Max words for section-level summaries
            document_max_words: Max words for document-level summaries
            section_size: Number of chunks per section
            cluster_size_range: (min, max) items per RAPTOR cluster (#2027)
        """
        self.chunk_max_words = chunk_max_words
        self.section_max_words = section_max_words
        self.document_max_words = document_max_words
        self.section_size = section_size
        self.cluster_size_range = cluster_size_range
        self.llm = get_llm_service()

    async def process(self, context: PipelineContext) -> PipelineContext:
        """
        Generate hierarchical summaries.

        Args:
            context: Pipeline context with chunks and entities

        Returns:
            Updated context with summaries
        """
        context.summaries = await self._summarize_levels(context)
        logger.info("Generated %s summaries", len(context.summaries))

        # RAPTOR tree building (#2051)
        if getattr(context, "embeddings", None) is not None:
            try:
                context.raptor_tree = await self.build_raptor_tree(context.chunks, context.embeddings)
                logger.info("Built RAPTOR tree with %d levels", len(context.raptor_tree))
            except Exception as exc:
                logger.warning("RAPTOR tree building failed (non-fatal): %s", exc)

        return context

    async def _summarize_levels(self, context: PipelineContext) -> List[Summary]:
        """Chunk, section and document summaries of the context's chunks, linked parent to child."""
        entities: List[Entity] = context.entities
        entity_map = build_entity_map(entities, include_canonical=False)

        chunk_summaries = await self._generate_chunk_summaries(context.chunks, entity_map, context)
        sections = self._group_into_sections(context.chunks)
        section_summaries = await self._generate_section_summaries(sections, chunk_summaries, entity_map, context)
        document_summary = await self._generate_document_summary(section_summaries, entity_map, context)

        all_summaries = chunk_summaries + section_summaries
        if document_summary:
            all_summaries.append(document_summary)
        return all_summaries

    def _group_into_sections(self, chunks: List[ProcessedChunk]) -> List[List[ProcessedChunk]]:
        """Group chunks into sections."""
        sections = []
        for i in range(0, len(chunks), self.section_size):
            section = chunks[i : i + self.section_size]
            sections.append(section)
        return sections

    async def _generate_chunk_summaries(
        self,
        chunks: List[ProcessedChunk],
        entity_map: Dict[str, Entity],
        context: PipelineContext,
    ) -> List[Summary]:
        """Generate chunk-level summaries."""
        summaries = []
        for chunk in chunks:
            summary = await self._summarize_text(
                chunk.content,
                [chunk.id],
                context.document_id or chunk.document_id,
                "chunk",
                self.chunk_max_words,
                entity_map,
            )
            if summary:
                summaries.append(summary)
        return summaries

    async def _generate_section_summaries(
        self,
        sections: List[List[ProcessedChunk]],
        chunk_summaries: List[Summary],
        entity_map: Dict[str, Entity],
        context: PipelineContext,
    ) -> List[Summary]:
        """Generate section-level summaries."""
        summaries = []
        chunk_summary_map = {s.source_chunk_ids[0]: s for s in chunk_summaries if s.source_chunk_ids}

        for section in sections:
            section_text = "\n\n".join([c.content for c in section])
            chunk_ids = [c.id for c in section]

            summary = await self._summarize_text(
                section_text,
                chunk_ids,
                context.document_id or section[0].document_id,
                "section",
                self.section_max_words,
                entity_map,
            )

            if summary:
                for chunk_id in chunk_ids:
                    if chunk_id in chunk_summary_map:
                        child = chunk_summary_map[chunk_id]
                        child.parent_summary_id = summary.id
                        summary.child_summary_ids.append(child.id)
                summaries.append(summary)

        return summaries

    async def _generate_document_summary(
        self,
        section_summaries: List[Summary],
        entity_map: Dict[str, Entity],
        context: PipelineContext,
    ) -> Summary | None:
        """Generate document-level summary."""
        if not section_summaries:
            return None

        combined_text = "\n\n".join([s.content for s in section_summaries])
        all_chunk_ids = []
        for s in section_summaries:
            all_chunk_ids.extend(s.source_chunk_ids)

        summary = await self._summarize_text(
            combined_text,
            all_chunk_ids,
            context.document_id or section_summaries[0].source_document_id,
            "document",
            self.document_max_words,
            entity_map,
        )

        if summary:
            for section in section_summaries:
                section.parent_summary_id = summary.id
                summary.child_summary_ids.append(section.id)

        return summary

    async def _generate_parsed(self, prompt: str) -> dict | None:
        """Call the LLM and parse its JSON reply; None when the response carries an error (#21917)."""
        response = await self.llm.chat(
            [{"role": "user", "content": prompt}], llm_type=LLMType.ANALYSIS, priority=AdmissionPriority.BACKGROUND
        )
        if response_failed(response, what="Summarization"):
            return None
        raw = parse_llm_json_response(response.content, fallback_dict=True)
        return raw if isinstance(raw, dict) else {"summary": "", "key_topics": [], "key_entities": []}

    async def _summarize_text(
        self,
        text: str,
        source_chunk_ids: List[UUID],
        document_id: UUID,
        level: SummaryLevel,
        max_words: int,
        entity_map: Dict[str, Entity],
    ) -> Summary | None:
        """Summarize text using LLM."""
        try:
            prompt = SUMMARY_PROMPT.format(max_words=max_words, text=text)
            parsed = await self._generate_parsed(prompt)
            if parsed is None:
                return None
            if not parsed.get("summary"):
                logger.warning("Summarization returned no summary text for a %s", level)
                return None

            return self._build_summary(parsed, text, level, source_chunk_ids, document_id, entity_map)
        except Exception as e:
            logger.error("Summarization failed: %s", e)
            return None

    def _build_summary(
        self,
        parsed: dict,
        source_text: str,
        level: SummaryLevel,
        source_chunk_ids: List[UUID],
        document_id: UUID,
        entity_map: Dict[str, Entity],
    ) -> Summary:
        """Construct a Summary from parsed LLM output (#1383)."""
        summary_text = parsed.get("summary", "")
        word_count = len(summary_text.split())
        original_words = len(source_text.split())

        return Summary(
            content=summary_text,
            level=level,
            source_chunk_ids=source_chunk_ids,
            source_document_id=document_id,
            key_topics=parsed.get("key_topics", []),
            key_entities=self._resolve_entity_ids(parsed.get("key_entities", []), entity_map),
            word_count=word_count,
            compression_ratio=word_count / original_words if original_words else 0.0,
        )

    def _parse_llm_response(self, content: str) -> dict:
        """
        Parse LLM JSON response for summarization. Delegates to shared util.

        Uses fallback_dict=True so plain-text responses become a summary dict
        rather than an empty list.

        Args:
            content: Raw LLM response text

        Returns:
            Parsed dict with 'summary', 'key_topics', 'key_entities' keys
        """
        raw = parse_llm_json_response(content, fallback_dict=True)
        if isinstance(raw, dict):
            return raw
        return {"summary": content, "key_topics": [], "key_entities": []}

    _resolve_entity_ids = staticmethod(resolve_entity_ids)

    # ---- RAPTOR recursive clustering (#2027) ----

    def _compute_n_clusters(self, n_items: int) -> int:
        """Derive cluster count from cluster_size_range."""
        min_size, max_size = self.cluster_size_range
        avg = (min_size + max_size) // 2
        return max(1, n_items // max(avg, 1))

    def _cluster_embeddings(
        self,
        embeddings: np.ndarray,
        n_clusters: int,
    ) -> np.ndarray:
        """K-means clustering on embeddings (#2027)."""
        from sklearn.cluster import KMeans

        n_clusters = min(n_clusters, len(embeddings))
        if n_clusters <= 1:
            return np.zeros(len(embeddings), dtype=int)
        kmeans = KMeans(n_clusters=n_clusters, random_state=42, n_init=10)
        return kmeans.fit_predict(embeddings)

    @staticmethod
    def _split_survivors(by_cluster: Dict[int, Summary], groups: Dict[int, list]) -> tuple:
        """Summaries plus the groups they came from, failed clusters dropped from both.

        Items and embeddings stay index-aligned only if a failed cluster leaves both (#21917).
        """
        return list(by_cluster.values()), {cid: groups[cid] for cid in by_cluster}

    def _group_by_cluster(
        self,
        items: list,
        labels: np.ndarray,
    ) -> Dict[int, list]:
        """Group items by cluster label."""
        groups: Dict[int, list] = {}
        for item, label in zip(items, labels):
            groups.setdefault(int(label), []).append(item)
        return groups

    async def build_raptor_tree(
        self,
        chunks: List[ProcessedChunk],
        embeddings: np.ndarray,
        document_id: str = "",
        max_levels: int = 3,
    ) -> Dict[str, list]:
        """
        Build RAPTOR tree: recursive cluster-then-summarize.

        Returns dict keyed by level: {"L0": [...], "L1": [...], ...}
        """
        entity_map = build_entity_map([], include_canonical=False)
        tree: Dict[str, list] = {"L0": list(chunks)}
        current_items = chunks
        current_embeddings = embeddings

        for level in range(1, max_levels + 1):
            if len(current_items) <= 1:
                break
            n_clusters = self._compute_n_clusters(len(current_items))
            if n_clusters <= 1:
                break
            labels = self._cluster_embeddings(current_embeddings, n_clusters)
            groups = self._group_by_cluster(current_items, labels)
            by_cluster = await self._summarize_group_map(groups, level, document_id, entity_map)
            summaries, survivors = self._split_survivors(by_cluster, groups)
            tree[f"L{level}"] = summaries
            current_items = summaries
            current_embeddings = self._compute_level_embeddings(survivors, labels, current_embeddings)
        return tree

    @staticmethod
    def _compute_level_embeddings(
        groups: Dict[int, list],
        labels,
        parent_embeddings,
    ):
        """Compute embeddings for the next RAPTOR level (#2044).

        Uses mean-pooling of child embeddings per cluster instead of
        random vectors so that L2+ clustering is semantically meaningful.
        """
        import numpy as np

        dim = parent_embeddings.shape[1]
        level_embeddings = []
        for cluster_id in sorted(groups.keys()):
            mask = labels == cluster_id
            if mask.any():
                level_embeddings.append(parent_embeddings[mask].mean(axis=0))
            else:
                level_embeddings.append(np.zeros(dim))
        return np.array(level_embeddings)

    @staticmethod
    def _provenance_of(item: object) -> List[UUID]:
        """The L0 chunk ids *item* stands for (#14968).

        An L1 group holds ``ProcessedChunk``s, each standing for itself. An L2+
        group holds ``Summary`` objects, each already citing the chunks beneath
        it -- so provenance accumulates as abstraction rises, instead of
        resetting at every level.

        Keyed on carrying ``source_chunk_ids`` rather than on ``isinstance``,
        because the discriminator is "does this already know its provenance",
        not which class expresses it.
        """
        existing = getattr(item, "source_chunk_ids", None)
        if existing is not None:
            return list(existing)
        own_id = getattr(item, "id", None)
        return [own_id] if own_id is not None else []

    async def _summarize_groups(
        self,
        groups: Dict[int, list],
        level: int,
        document_id: str,
        entity_map: dict,
    ) -> List[Summary]:
        """Summarize each cluster group into a Summary."""
        return list((await self._summarize_group_map(groups, level, document_id, entity_map)).values())

    def _collect_chunk_ids(self, items: list) -> List[UUID]:
        """Provenance ids of *items*, deduped in first-contribution order (#14968).

        Previously hardcoded to ``[]``, which left every node above L0 uncitable.
        """
        chunk_ids: List[UUID] = []
        seen: set = set()
        for item in items:
            for chunk_id in self._provenance_of(item):
                if chunk_id not in seen:
                    seen.add(chunk_id)
                    chunk_ids.append(chunk_id)
        return chunk_ids

    @staticmethod
    def _link_children(items: list, summary: Summary) -> None:
        """Wire parent<->child links so the tree is walkable both ways (#14968)."""
        for item in items:
            if isinstance(item, Summary):
                item.parent_summary_id = summary.id
                summary.child_summary_ids.append(item.id)

    async def _summarize_group_map(
        self,
        groups: Dict[int, list],
        level: int,
        document_id: str,
        entity_map: dict,
    ) -> Dict[int, Summary]:
        """Summarize each cluster group; map cluster id -> Summary for successes only."""
        summaries: Dict[int, Summary] = {}
        for cluster_id, items in sorted(groups.items()):
            text = "\n\n".join(getattr(i, "content", str(i)) for i in items)
            summary = await self._summarize_text(
                text,
                max_words=self.section_max_words,
                entity_map=entity_map,
                document_id=document_id,
                # #14968: SummaryLevel is Literal["chunk","section","document"],
                # a type alias with no members -- `SummaryLevel.SECTION` raised
                # AttributeError on every call, swallowed by the broad
                # `except Exception` around build_raptor_tree that logs
                # "non-fatal" at warning level. So the tree above L0 was never
                # built at all, which is why nothing ever noticed it had no
                # provenance. recursive_summarizer.py passes the plain string.
                level="section",
                source_chunk_ids=self._collect_chunk_ids(items),
            )
            if summary:
                self._link_children(items, summary)
                summaries[cluster_id] = summary
        return summaries
