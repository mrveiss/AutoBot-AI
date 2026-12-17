# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A refiner answer with no RELEVANT line is not relevant, and cannot loop past max_rounds."""

from unittest.mock import AsyncMock, patch

import pytest

from rlm.rag_refiner import AdaptiveRAGRefiner


@pytest.mark.parametrize("raw", ["", "garbage", "SCORE: 0.9\nREASON: fine", "RELEVANT yes"])
def test_a_missing_relevant_line_is_not_relevant(raw):
    assert AdaptiveRAGRefiner._parse(raw).is_relevant is False


def test_an_explicit_yes_is_still_relevant():
    assert AdaptiveRAGRefiner._parse("RELEVANT: yes\nSCORE: 0.9").is_relevant is True


@pytest.mark.asyncio
async def test_a_missing_line_with_no_refined_query_stops_after_one_search():
    refiner = AdaptiveRAGRefiner()
    search = AsyncMock(return_value=[type("R", (), {"content": "x"})()])
    with patch.object(AdaptiveRAGRefiner, "_call_llm", AsyncMock(return_value="no structure")):
        _, history = await refiner.adaptive_refine("q", search)
    assert len(history) == 1 and search.await_count == 1


@pytest.mark.asyncio
async def test_a_refined_query_every_round_is_bounded_by_max_reflections():
    refiner = AdaptiveRAGRefiner()
    search = AsyncMock(return_value=[type("R", (), {"content": "x"})()])
    raw = "REFINED_QUERY: again"
    with patch.object(AdaptiveRAGRefiner, "_call_llm", AsyncMock(return_value=raw)):
        _, history = await refiner.adaptive_refine("q", search)
    assert len(history) == refiner.config.max_reflections + 1


@pytest.mark.asyncio
async def test_a_raising_evaluator_is_not_relevant_and_stops_within_the_bound():
    refiner = AdaptiveRAGRefiner()
    search = AsyncMock(return_value=[type("R", (), {"content": "x"})()])
    with patch.object(AdaptiveRAGRefiner, "_call_llm", AsyncMock(side_effect=RuntimeError("down"))):
        _, history = await refiner.adaptive_refine("q", search)
    assert history[0]["is_relevant"] is False
    assert len(history) <= refiner.config.max_reflections + 1
