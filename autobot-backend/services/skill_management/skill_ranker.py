# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Relevance Ranker

Issue #4337: Rank skills by embedding similarity to conversation context at prompt time.

Features:
- Rank the enabled skills of the backend's own skill registry (#24214)
- Rank by embedding similarity to conversation context
- Filter by agent platform (local vs. Telegram, etc.)
- Performance: ranking <100ms
"""

import asyncio
import time
from typing import Dict, List

from autobot_shared.embedding_model import active_embedding_model
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import QueryDefaults
from knowledge.embedding_cache import get_embedding_cache
from services.npu_client import generate_embeddings_batch_with_fallback
from skills.registry import get_skill_registry

logger = get_logger(__name__)


class SkillRanker:
    """Ranks the registry's enabled skills by embedding similarity to conversation context."""

    def __init__(self, default_top_k: int = QueryDefaults.DEFAULT_TOP_K) -> None:
        """``default_top_k``: how many skills ``rank_skills`` returns when the caller names no number."""
        self.default_top_k = default_top_k

    async def _fetch_active_skills(self) -> List[Dict] | None:
        """The enabled skills of the skill registry; None when the registry could not be read."""
        try:
            listed = get_skill_registry().list_skills()
        except Exception as e:
            logger.error("Could not read the skill registry: %s", e)
            return None
        return [
            {"id": skill["name"], "name": skill["name"], "description": skill["description"]}
            for skill in listed
            if skill["enabled"]
        ]

    def _cosine_similarity(self, embedding1: List[float], embedding2: List[float]) -> float:
        """
        Calculate cosine similarity between two embeddings.

        Args:
            embedding1: First embedding vector
            embedding2: Second embedding vector

        Returns:
            Cosine similarity score (0-1)
        """
        if not embedding1 or not embedding2:
            return 0.0

        # Dot product
        dot_product = sum(a * b for a, b in zip(embedding1, embedding2))

        # Magnitudes
        mag1 = sum(a * a for a in embedding1) ** 0.5
        mag2 = sum(b * b for b in embedding2) ** 0.5

        if mag1 == 0 or mag2 == 0:
            return 0.0

        return dot_product / (mag1 * mag2)

    async def _embed(self, texts: List[str]) -> List[List[float] | None]:
        """One vector per text from the backend's embedding call; None where none is available.

        Vectors are kept in the shared embedding cache under (model, text), so only a new or changed text,
        or a new model, is embedded again. The texts not held go out as one batch.
        """
        try:
            model = await asyncio.to_thread(active_embedding_model)  # may read Redis
            cache = get_embedding_cache()
            vectors = [await cache.get(text, model=model) for text in texts]
            missing = [i for i, vector in enumerate(vectors) if not vector]
            if missing:
                fetched = await generate_embeddings_batch_with_fallback([texts[i] for i in missing], model_name=model)
                for i, vector in zip(missing, fetched):
                    vectors[i] = vector
                    if vector:
                        await cache.put(texts[i], vector, model=model)
            return vectors
        except Exception as e:
            logger.warning("No embeddings for skill ranking: %s", e)
            return [None] * len(texts)

    def _filter_by_platform(self, skills: List[Dict], platform: str | None = None) -> List[Dict]:
        """
        Filter skills by agent platform.

        Args:
            skills: List of skill dictionaries
            platform: Platform name to filter by (e.g., 'local', 'telegram')
                     None = return all skills

        Returns:
            Filtered list of skills
        """
        if not platform:
            return skills

        return [skill for skill in skills if skill.get("platform") == platform or skill.get("platform") is None]

    async def rank_skills(
        self,
        context: str,
        platform: str | None = None,
        top_k: int | None = None,
    ) -> List[Dict]:
        """
        Rank skills by embedding similarity to conversation context.

        The registry is read on every call, so a disabled skill leaves at once.
        Total execution time target: <100ms.

        Args:
            context: Conversation context or user query to rank skills against
            platform: Optional platform filter ('local', 'telegram', etc.)
            top_k: Number of top skills to return (default: self.default_top_k)

        Returns:
            List of top-ranked skills sorted by relevance (highest first)
        """
        if not context or len(context.strip()) == 0:
            logger.warning("Empty context provided to rank_skills")
            return []

        top_k = top_k or self.default_top_k
        start_time = time.time()

        try:
            skills = await self._fetch_active_skills()
            if skills is None:
                return []  # the failed read is already logged
            if not skills:
                logger.info("The skill registry has no enabled skill")
                return []

            # Filter by platform
            filtered_skills = self._filter_by_platform(skills, platform)

            if not filtered_skills:
                logger.warning("No skills match platform filter: %s", platform)
                return []

            texts = [f"{skill.get('name', '')} {skill.get('description', '')}" for skill in filtered_skills]
            context_embedding, *skill_embeddings = await self._embed([context, *texts])
            if not context_embedding:
                logger.warning("Failed to get embedding for context")
                # Fallback: return top skills without ranking
                return filtered_skills[:top_k]

            # Rank skills by similarity; a skill with no vector scores lowest
            ranked_skills = [
                {**skill, "_similarity_score": self._cosine_similarity(context_embedding, vector or [])}
                for skill, vector in zip(filtered_skills, skill_embeddings)
            ]

            # Sort by similarity (descending)
            ranked_skills.sort(key=lambda x: x.get("_similarity_score", 0), reverse=True)

            # Limit to top_k
            result = ranked_skills[:top_k]

            elapsed_ms = (time.time() - start_time) * 1000
            logger.info("Ranked %d skills in %.1fms (top %d returned)", len(ranked_skills), elapsed_ms, len(result))

            # Log warning if performance target exceeded
            if elapsed_ms > 100:
                logger.warning("Skill ranking took %.1fms (target: <100ms)", elapsed_ms)

            return result

        except Exception as e:
            logger.error("Error ranking skills: %s", e)
            return []


# Global instance
_skill_ranker: SkillRanker | None = None


def get_skill_ranker() -> SkillRanker:
    """Get or create the global skill ranker instance."""
    global _skill_ranker
    if _skill_ranker is None:
        _skill_ranker = SkillRanker()
    return _skill_ranker
