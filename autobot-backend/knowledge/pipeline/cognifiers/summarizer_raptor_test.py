# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for RAPTOR recursive clustering in HierarchicalSummarizer (#2027, #2051)."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import numpy as np
import pytest

sklearn = pytest.importorskip("sklearn")

from knowledge.pipeline.base import PipelineContext
from knowledge.pipeline.cognifiers.summarizer import HierarchicalSummarizer


class TestClusterEmbeddings:
    """Test k-means clustering on embeddings."""

    def test_clusters_similar_vectors(self):
        summarizer = HierarchicalSummarizer()
        embeddings = np.array(
            [
                [1.0, 0.0],
                [0.9, 0.1],
                [0.0, 1.0],
                [0.1, 0.9],
            ]
        )
        labels = summarizer._cluster_embeddings(embeddings, n_clusters=2)
        assert labels[0] == labels[1]
        assert labels[2] == labels[3]
        assert labels[0] != labels[2]

    def test_single_item_returns_zero_label(self):
        summarizer = HierarchicalSummarizer()
        embeddings = np.array([[1.0, 0.0]])
        labels = summarizer._cluster_embeddings(embeddings, n_clusters=1)
        assert labels[0] == 0


class TestComputeNClusters:
    """Test cluster count derivation."""

    def test_default_range(self):
        s = HierarchicalSummarizer(cluster_size_range=(3, 10))
        assert s._compute_n_clusters(20) == 3  # 20 // 6 = 3

    def test_small_input(self):
        s = HierarchicalSummarizer(cluster_size_range=(3, 10))
        assert s._compute_n_clusters(2) == 1

    def test_custom_range(self):
        s = HierarchicalSummarizer(cluster_size_range=(2, 4))
        assert s._compute_n_clusters(9) == 3  # 9 // 3 = 3


class TestGroupByCluster:
    """Test grouping items by label."""

    def test_groups_correctly(self):
        s = HierarchicalSummarizer()
        items = ["a", "b", "c", "d"]
        labels = np.array([0, 1, 0, 1])
        groups = s._group_by_cluster(items, labels)
        assert groups[0] == ["a", "c"]
        assert groups[1] == ["b", "d"]


class TestBuildRaptorTree:
    """Test full RAPTOR tree building."""

    @pytest.mark.asyncio
    async def test_single_chunk_no_clustering(self):
        s = HierarchicalSummarizer()
        chunk = MagicMock()
        chunk.content = "Single chunk content"
        embeddings = np.array([[1.0, 0.0]])
        tree = await s.build_raptor_tree([chunk], embeddings)
        assert "L0" in tree
        assert len(tree["L0"]) == 1
        assert "L1" not in tree


class TestRaptorAlignmentWhenClusterFails:
    """A failed cluster drops its summary AND its embedding together (#21917)."""

    @pytest.mark.asyncio
    async def test_next_level_embeddings_follow_surviving_clusters(self):
        s = HierarchicalSummarizer()
        chunks = [MagicMock(content=c, id=uuid4()) for c in ("a1", "a2", "b1", "b2", "c1", "c2")]
        embeddings = np.array([[1.0, 0.0], [3.0, 0.0], [0.0, 1.0], [0.0, 3.0], [5.0, 5.0], [7.0, 7.0]])

        async def fake_summarize(text, **kwargs):
            if "b1" in text:
                return None  # the middle cluster fails
            return MagicMock(content=f"S:{text}", source_chunk_ids=[], id=uuid4())

        seen = []

        def fake_cluster(emb, n_clusters):
            seen.append(np.array(emb))
            return np.array([0, 0, 1, 1, 2, 2]) if len(seen) == 1 else np.array([0, 1])

        with (
            patch.object(s, "_summarize_text", AsyncMock(side_effect=fake_summarize)),
            patch.object(s, "_cluster_embeddings", side_effect=fake_cluster),
            patch.object(s, "_compute_n_clusters", return_value=3),
        ):
            tree = await s.build_raptor_tree(chunks, embeddings, max_levels=2)

        assert len(tree["L1"]) == 2
        level2_input = seen[1]
        assert len(level2_input) == len(tree["L1"])
        np.testing.assert_allclose(level2_input[0], [2.0, 0.0])  # mean of cluster a
        np.testing.assert_allclose(level2_input[1], [6.0, 6.0])  # mean of cluster c, not b


class TestProcessPopulatesRaptorTree:
    """Verify process() wires build_raptor_tree when embeddings are present (#2051)."""

    @pytest.mark.asyncio
    async def test_raptor_tree_set_when_embeddings_present(self):
        """process() must populate context.raptor_tree when context.embeddings is set."""
        s = HierarchicalSummarizer()

        # Stub every LLM call so no real network I/O occurs.
        stub_summary = MagicMock()
        stub_summary.id = "s1"
        stub_summary.content = "stub"
        stub_summary.parent_summary_id = None
        stub_summary.child_summary_ids = []

        context = PipelineContext()
        chunk = MagicMock()
        chunk.content = "chunk content"
        chunk.id = "c1"
        chunk.document_id = "doc1"
        context.chunks = [chunk]
        context.embeddings = np.array([[1.0, 0.0]])

        fake_tree = {"L0": [chunk]}

        with patch.object(s, "_summarize_text", new=AsyncMock(return_value=stub_summary)):
            with patch.object(s, "build_raptor_tree", new=AsyncMock(return_value=fake_tree)):
                result = await s.process(context)

        assert result.raptor_tree is not None
        assert "L0" in result.raptor_tree

    @pytest.mark.asyncio
    async def test_raptor_tree_skipped_when_no_embeddings(self):
        """process() must leave context.raptor_tree as None when no embeddings."""
        s = HierarchicalSummarizer()

        stub_summary = MagicMock()
        stub_summary.id = "s1"
        stub_summary.content = "stub"
        stub_summary.parent_summary_id = None
        stub_summary.child_summary_ids = []

        context = PipelineContext()
        chunk = MagicMock()
        chunk.content = "chunk content"
        chunk.id = "c1"
        chunk.document_id = "doc1"
        context.chunks = [chunk]
        # embeddings intentionally left as None

        with patch.object(s, "_summarize_text", new=AsyncMock(return_value=stub_summary)):
            with patch.object(s, "build_raptor_tree", new=AsyncMock()) as mock_brt:
                result = await s.process(context)

        mock_brt.assert_not_called()
        assert result.raptor_tree is None


class TestErrorResponseIsTransient:
    """#21917: an admission-timeout error response yields no summary instead of an empty one."""

    @pytest.mark.asyncio
    async def test_error_response_returns_none_and_logs(self):
        from types import SimpleNamespace

        s = HierarchicalSummarizer()
        s.llm = MagicMock()
        s.llm.chat = AsyncMock(return_value=SimpleNamespace(content="", error="admission timeout: x"))
        with patch("knowledge.pipeline.cognifiers.llm_utils.logger") as log:
            result = await s._summarize_text("some text here", [], "doc1", "chunk", 50, {})
        assert result is None
        log.warning.assert_called_once()
