# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23282: only a leading YES reads as SUFFICIENT; a substring never does."""

import asyncio

import pytest

from services.context_sufficiency import SufficiencyVerdict, _parse_llm_verdict


def _verdict(answer):
    result = _parse_llm_verdict(answer, 1.0)
    return None if result is None else result.verdict


@pytest.mark.parametrize("answer", ["YES", "YES.", "yes", "  Yes!\n", "YES, it does."])
def test_a_plain_yes_is_sufficient(answer):
    assert _verdict(answer) == SufficiencyVerdict.SUFFICIENT


@pytest.mark.parametrize(
    "answer",
    [
        "NO, IT DOES NOT. YES, PARTS ARE RELEVANT",
        "I CANNOT SAY YES",
        "YES BUT NO",
        "YES, NOT SUFFICIENT",
        "Yes, but insufficient",
        "YES, IT ISN'T",
        "NO, YES",
    ],
)
def test_a_negated_or_mixed_answer_is_not_sufficient(answer):
    assert _verdict(answer) != SufficiencyVerdict.SUFFICIENT


@pytest.mark.parametrize("answer", ["EYES", "YESTERDAY", "EYES ON THE PRIZE", ""])
def test_a_word_containing_yes_is_not_sufficient(answer):
    assert _verdict(answer) is None


@pytest.mark.parametrize("answer", ["NO", "No.", "NO, MISSING DATA"])
def test_a_leading_no_is_insufficient(answer):
    assert _verdict(answer) == SufficiencyVerdict.INSUFFICIENT


def test_a_word_starting_with_no_is_not_a_verdict():
    assert _verdict("NOTHING USEFUL") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["EYES", "I CANNOT SAY YES", ""])
async def test_a_consulted_llm_with_an_unparseable_answer_is_insufficient(answer):
    from unittest.mock import AsyncMock, MagicMock, patch

    from services.context_sufficiency import _llm_evaluate

    llm = MagicMock(chat=AsyncMock(return_value=MagicMock(content=answer)))
    with (
        patch("services.llm_service.get_llm_service", return_value=llm),
        patch("services.context_sufficiency.response_failed", return_value=False),
    ):
        result = await _llm_evaluate("q", "ctx", 1.0)
    assert result is not None and result.verdict == SufficiencyVerdict.INSUFFICIENT


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("down"), asyncio.TimeoutError()])
async def test_a_consulted_llm_that_errors_or_times_out_is_insufficient(error):
    from unittest.mock import AsyncMock, MagicMock, patch

    from services.context_sufficiency import _llm_evaluate

    llm = MagicMock(chat=AsyncMock(side_effect=error))
    with patch("services.llm_service.get_llm_service", return_value=llm):
        result = await _llm_evaluate("q", "ctx", 1.0)
    assert result is not None and result.verdict == SufficiencyVerdict.INSUFFICIENT


@pytest.mark.asyncio
async def test_the_heuristic_only_path_is_unchanged_when_the_llm_pass_is_off():
    from unittest.mock import patch

    from services.context_sufficiency import ContextSufficiencyEvaluator, SufficiencyConfig

    evaluator = ContextSufficiencyEvaluator(SufficiencyConfig(enable_llm_pass=False))
    with patch("services.context_sufficiency._llm_evaluate") as llm:
        await evaluator.evaluate("some query words here", "short")
    llm.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("llm_pass", [True, False])
async def test_total_evaluations_counts_each_evaluation_once(llm_pass):
    from unittest.mock import AsyncMock, MagicMock, patch

    from services.context_sufficiency import ContextSufficiencyEvaluator, SufficiencyConfig

    evaluator = ContextSufficiencyEvaluator(SufficiencyConfig(enable_llm_pass=llm_pass))
    llm = MagicMock(chat=AsyncMock(side_effect=RuntimeError("down")))
    with patch("services.llm_service.get_llm_service", return_value=llm):
        result = await evaluator.evaluate("some query words here", "some query words here and a bit more context text")
    stats = evaluator.get_stats()
    assert stats["total_evaluations"] == 1
    if result.llm_used:
        assert result.verdict == SufficiencyVerdict.INSUFFICIENT
        assert stats["heuristic_inconclusive"] == 1 and stats["insufficient"] == 1
