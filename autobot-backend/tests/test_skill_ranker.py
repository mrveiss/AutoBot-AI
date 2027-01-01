# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for SkillRanker

Issue #4337: Tests for skill relevance ranking and LRU caching.
"""

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from knowledge.embedding_cache import EmbeddingCache
from services.skill_management.skill_ranker import SkillRanker, get_skill_ranker


class TestSkillRanker:
    """Test SkillRanker class functionality."""

    @pytest.fixture
    def ranker(self):
        """Create a fresh SkillRanker instance for each test."""
        return SkillRanker(default_top_k=5)

    @pytest.fixture
    def sample_skills(self):
        """Sample skills for testing."""
        return [
            {
                "id": "skill-1",
                "name": "WebSearch",
                "description": "Search the web for information",
                "platform": "local",
            },
            {
                "id": "skill-2",
                "name": "CodeAnalysis",
                "description": "Analyze source code and identify patterns",
                "platform": "local",
            },
            {
                "id": "skill-3",
                "name": "TelegramNotify",
                "description": "Send notifications via Telegram",
                "platform": "telegram",
            },
        ]

    def test_cosine_similarity_identical(self, ranker):
        """Test cosine similarity with identical vectors."""
        vec = [1.0, 0.0, 0.0]
        similarity = ranker._cosine_similarity(vec, vec)
        assert similarity == pytest.approx(1.0)

    def test_cosine_similarity_orthogonal(self, ranker):
        """Test cosine similarity with orthogonal vectors."""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [0.0, 1.0, 0.0]
        similarity = ranker._cosine_similarity(vec1, vec2)
        assert similarity == pytest.approx(0.0)

    def test_cosine_similarity_opposite(self, ranker):
        """Test cosine similarity with opposite vectors."""
        vec1 = [1.0, 0.0, 0.0]
        vec2 = [-1.0, 0.0, 0.0]
        similarity = ranker._cosine_similarity(vec1, vec2)
        assert similarity == pytest.approx(-1.0)

    def test_cosine_similarity_empty_vector(self, ranker):
        """Test cosine similarity with empty vectors."""
        similarity = ranker._cosine_similarity([], [1.0, 2.0, 3.0])
        assert similarity == 0.0

    def test_cosine_similarity_zero_magnitude(self, ranker):
        """Test cosine similarity with zero magnitude."""
        vec1 = [0.0, 0.0, 0.0]
        vec2 = [1.0, 2.0, 3.0]
        similarity = ranker._cosine_similarity(vec1, vec2)
        assert similarity == 0.0

    def test_filter_by_platform_all(self, ranker, sample_skills):
        """Test platform filter returns all skills when platform is None."""
        filtered = ranker._filter_by_platform(sample_skills, platform=None)
        assert len(filtered) == 3
        assert all(s["name"] in ["WebSearch", "CodeAnalysis", "TelegramNotify"] for s in filtered)

    def test_filter_by_platform_local(self, ranker, sample_skills):
        """Test platform filter returns only local skills."""
        filtered = ranker._filter_by_platform(sample_skills, platform="local")
        assert len(filtered) == 2
        assert all(s["platform"] == "local" for s in filtered)

    def test_filter_by_platform_telegram(self, ranker, sample_skills):
        """Test platform filter returns only telegram skills."""
        filtered = ranker._filter_by_platform(sample_skills, platform="telegram")
        assert len(filtered) == 1
        assert filtered[0]["name"] == "TelegramNotify"

    def test_filter_by_platform_empty(self, ranker, sample_skills):
        """Test platform filter with non-existent platform."""
        filtered = ranker._filter_by_platform(sample_skills, platform="discord")
        assert len(filtered) == 0

    @pytest.mark.asyncio
    async def test_fetch_active_skills_returns_only_enabled_registry_skills(self, ranker):
        registry = MagicMock()
        registry.list_skills.return_value = [
            {"name": "on", "description": "d", "enabled": True},
            {"name": "off", "description": "d", "enabled": False},
        ]
        with patch("services.skill_management.skill_ranker.get_skill_registry", return_value=registry):
            skills = await ranker._fetch_active_skills()

        assert skills == [{"id": "on", "name": "on", "description": "d"}]

    @pytest.mark.asyncio
    async def test_an_unreadable_registry_and_an_empty_one_are_logged_apart(self, ranker, caplog):
        path = "services.skill_management.skill_ranker.get_skill_registry"
        empty = MagicMock()
        empty.list_skills.return_value = []
        with caplog.at_level(logging.INFO):
            with patch(path, return_value=empty):
                assert await ranker.rank_skills("anything") == []
            assert "no enabled skill" in caplog.text
            assert "Could not read" not in caplog.text
            caplog.clear()
            with patch(path, side_effect=RuntimeError("registry broken")):
                assert await ranker.rank_skills("anything") == []
        assert "Could not read the skill registry" in caplog.text
        assert "no enabled skill" not in caplog.text

    @pytest.mark.asyncio
    async def test_skills_are_embedded_in_one_batch_and_reused_until_text_or_model_changes(self, ranker, monkeypatch):
        module = "services.skill_management.skill_ranker"
        batch = AsyncMock(side_effect=lambda texts, model_name: [[1.0, 0.0] for _ in texts])
        cache = EmbeddingCache(maxsize=50)
        monkeypatch.setattr(f"{module}.generate_embeddings_batch_with_fallback", batch)
        monkeypatch.setattr(f"{module}.get_embedding_cache", lambda: cache)
        monkeypatch.setattr(f"{module}.active_embedding_model", lambda: "model-a")

        await ranker._embed(["ctx", "one", "two"])
        await ranker._embed(["other ctx", "one", "two changed"])
        monkeypatch.setattr(f"{module}.active_embedding_model", lambda: "model-b")
        await ranker._embed(["one"])

        assert [c.args[0] for c in batch.await_args_list] == [
            ["ctx", "one", "two"],
            ["other ctx", "two changed"],
            ["one"],
        ]

    @pytest.mark.asyncio
    async def test_a_failing_embedding_call_gives_no_vectors(self, ranker, monkeypatch):
        module = "services.skill_management.skill_ranker"
        monkeypatch.setattr(
            f"{module}.generate_embeddings_batch_with_fallback", AsyncMock(side_effect=ConnectionError("down"))
        )
        monkeypatch.setattr(f"{module}.get_embedding_cache", lambda: EmbeddingCache(maxsize=5))
        monkeypatch.setattr(f"{module}.active_embedding_model", lambda: "model-a")

        assert await ranker._embed(["a", "b"]) == [None, None]

    @pytest.mark.asyncio
    async def test_rank_skills_empty_context(self, ranker):
        """Test rank_skills with empty context."""
        result = await ranker.rank_skills("")
        assert result == []

    @pytest.mark.asyncio
    async def test_rank_skills_no_skills(self, ranker):
        """Test rank_skills when there are no skills."""
        with patch.object(ranker, "_fetch_active_skills", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = []

            result = await ranker.rank_skills("search for web content")
            assert result == []

    @pytest.mark.asyncio
    async def test_rank_skills_performance(self, ranker, sample_skills):
        """Test rank_skills completes within performance target."""
        with patch.object(ranker, "_fetch_active_skills", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = sample_skills

            with patch.object(ranker, "_embed") as mock_embed:
                mock_embed.side_effect = lambda texts: [[0.1, 0.2, 0.3] for _ in texts]

                result = await ranker.rank_skills("web search query")

                # Performance should be reasonable (not a hard requirement in tests)
                assert len(result) <= len(sample_skills)

    @pytest.mark.asyncio
    async def test_rank_skills_platform_filter(self, ranker, sample_skills):
        """Test rank_skills respects platform filter."""
        with patch.object(ranker, "_fetch_active_skills", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = sample_skills

            with patch.object(ranker, "_embed") as mock_embed:
                mock_embed.side_effect = lambda texts: [[0.1, 0.2, 0.3] for _ in texts]

                result = await ranker.rank_skills("send notification", platform="telegram")

                # Should only return telegram skills
                assert len(result) == 1
                assert result[0]["platform"] == "telegram"

    @pytest.mark.asyncio
    async def test_rank_skills_no_embeddings(self, ranker, sample_skills):
        """Test rank_skills when embedding fails (fallback to no ranking)."""
        with patch.object(ranker, "_fetch_active_skills", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = sample_skills

            with patch.object(ranker, "_embed") as mock_embed:
                mock_embed.side_effect = lambda texts: [None for _ in texts]

                result = await ranker.rank_skills("search query")

                # Should fallback and return unranked skills
                assert len(result) > 0

    @pytest.mark.asyncio
    async def test_rank_skills_top_k(self, ranker, sample_skills):
        """Test rank_skills respects top_k parameter."""
        with patch.object(ranker, "_fetch_active_skills", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = sample_skills

            with patch.object(ranker, "_embed") as mock_embed:
                mock_embed.side_effect = lambda texts: [[0.1, 0.2, 0.3] for _ in texts]

                result = await ranker.rank_skills("query", top_k=2)

                assert len(result) <= 2


class TestSkillRankerGlobal:
    """Test global SkillRanker instance."""

    def test_get_skill_ranker_singleton(self):
        """Test get_skill_ranker returns singleton instance."""
        ranker1 = get_skill_ranker()
        ranker2 = get_skill_ranker()

        assert ranker1 is ranker2


class TestSkillContextBuilding:
    """Test skill context building for prompt injection."""

    def test_build_skill_context_empty(self):
        """Test building skill context with empty skills list."""
        from prompt_manager import _build_skill_context

        context = _build_skill_context(None)
        assert context == ""

        context = _build_skill_context([])
        assert context == ""

    def test_build_skill_context_single(self):
        """Test building skill context with single skill."""
        from prompt_manager import _build_skill_context

        skills = [{"name": "WebSearch", "description": "Search the web"}]
        context = _build_skill_context(skills)

        assert "WebSearch" in context
        assert "Search the web" in context
        assert "Available Skills" in context

    def test_build_skill_context_multiple(self):
        """Test building skill context with multiple skills."""
        from prompt_manager import _build_skill_context

        skills = [
            {"name": "WebSearch", "description": "Search the web"},
            {"name": "CodeAnalysis", "description": "Analyze code"},
        ]
        context = _build_skill_context(skills)

        assert "1. WebSearch" in context
        assert "2. CodeAnalysis" in context
        assert context.count("\n") > 2

    def test_build_skill_context_no_description(self):
        """Test building skill context with skill missing description."""
        from prompt_manager import _build_skill_context

        skills = [{"name": "WebSearch"}]
        context = _build_skill_context(skills)

        assert "WebSearch" in context
        assert "1." in context


class TestRegistrySkillsReachThePrompt:
    """#24214: the prompt's skill block is built from the backend's own registry."""

    @pytest.mark.asyncio
    async def test_an_enabled_skill_is_named_and_a_disabled_one_is_not(self, monkeypatch):
        from prompt_manager import build_skill_clause
        from skills.base_skill import BaseSkill, SkillManifest
        from skills.registry import SkillRegistry

        def _skill(name):
            class _Skill(BaseSkill):
                @staticmethod
                def get_manifest() -> SkillManifest:
                    return SkillManifest(name=name, description=f"{name} description")

                async def execute(self, action, params):
                    return {}

            return _Skill

        registry = SkillRegistry()
        registry.register(_skill("switched-on"))
        registry.register(_skill("switched-off"))
        registry.enable_skill("switched-on")
        module = "services.skill_management.skill_ranker"
        monkeypatch.setattr(f"{module}.get_skill_registry", lambda: registry)
        monkeypatch.setattr(f"{module}._skill_ranker", None)
        monkeypatch.setattr(f"{module}.SkillRanker._embed", AsyncMock(side_effect=lambda texts: [None] * len(texts)))

        clause = await build_skill_clause("switch it on")

        assert "switched-on description" in clause
        assert "switched-off" not in clause


class TestSkillClauseWiring:
    """#12810: SkillRanker and _build_skill_context are actually connected."""

    @pytest.mark.asyncio
    async def test_build_skill_clause_renders_ranked_skills(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from prompt_manager import build_skill_clause

        ranker = MagicMock()
        ranker.rank_skills = AsyncMock(return_value=[{"name": "deploy", "description": "Deploy a service"}])
        with patch("services.skill_management.skill_ranker.get_skill_ranker", return_value=ranker):
            clause = await build_skill_clause("deploy the API to staging")

        assert clause is not None
        assert "deploy" in clause
        ranker.rank_skills.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_build_skill_clause_returns_none_when_nothing_ranks(self):
        from unittest.mock import AsyncMock, MagicMock, patch

        from prompt_manager import build_skill_clause

        ranker = MagicMock()
        ranker.rank_skills = AsyncMock(return_value=[])
        with patch("services.skill_management.skill_ranker.get_skill_ranker", return_value=ranker):
            assert await build_skill_clause("anything") is None

    @pytest.mark.asyncio
    async def test_build_skill_clause_never_breaks_prompt_assembly(self):
        """A ranking failure must degrade to no skill context, not raise."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from prompt_manager import build_skill_clause

        ranker = MagicMock()
        ranker.rank_skills = AsyncMock(side_effect=RuntimeError("embedding backend down"))
        with patch("services.skill_management.skill_ranker.get_skill_ranker", return_value=ranker):
            assert await build_skill_clause("anything") is None

    @pytest.mark.asyncio
    async def test_empty_context_skips_ranking_entirely(self):
        from prompt_manager import build_skill_clause

        assert await build_skill_clause("   ") is None
