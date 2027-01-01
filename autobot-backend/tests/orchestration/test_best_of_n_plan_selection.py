# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for #10583 — inference-time best-of-N plan selection.

Verifies:
- Flag OFF → exactly one plan generated, zero judge calls.
- Flag ON, seeded judge with fixed scores → top-ranked plan is returned,
  rejected candidates + scores appear on context["plan_selection"].
- _select_best_plan with N=3 candidates + fixed scores picks the highest score.
- _score_plan failure is non-fatal (returns 0.0, selection continues).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared import ssot_config
from orchestrator import Orchestrator

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_plan(plan_id: str, execution_strategy: str = "sequential"):
    return SimpleNamespace(plan_id=plan_id, tasks=[], execution_strategy=execution_strategy, metadata={})


def _planner(plans: list, scores: dict) -> SimpleNamespace:
    """What ``_select_best_plan`` reads from its orchestrator: generation, scoring, the fallback plan."""
    return SimpleNamespace(
        _generate_single_plan=AsyncMock(side_effect=plans),
        _score_plan=AsyncMock(side_effect=lambda plan, goal: scores[plan.plan_id]),
        _strategy_planner=MagicMock(),
    )


# ---------------------------------------------------------------------------
# Tests for _score_plan and _select_best_plan
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_score_plan_returns_judge_score():
    """_score_plan delegates to TaskOutcomeJudge, scoped to the plan's tenant."""
    plan = _make_plan("plan-abc")
    plan.metadata["tenant_id"] = "t-1"

    with patch("judges.task_outcome_judge.TaskOutcomeJudge") as judge:
        judge.return_value.evaluate_task_outcome = AsyncMock(return_value=SimpleNamespace(overall_score=0.82))
        score = await Orchestrator._score_plan(object(), plan, "deploy service")

    assert score == 0.82
    judge.return_value.evaluate_task_outcome.assert_awaited_once_with(
        task_type="planning", goal="deploy service", output="[]", strategy_used="sequential", tenant_id="t-1"
    )


@pytest.mark.asyncio
async def test_a_failed_scoring_counts_as_zero():
    with patch("judges.task_outcome_judge.TaskOutcomeJudge", side_effect=RuntimeError("judge down")):
        assert await Orchestrator._score_plan(object(), _make_plan("p"), "goal") == 0.0


@pytest.mark.asyncio
async def test_select_best_plan_picks_highest_score():
    """_select_best_plan returns the plan with the highest judge score."""
    plans = [_make_plan(f"plan-{i}") for i in range(3)]
    orchestrator = _planner(plans, {"plan-0": 0.5, "plan-1": 0.9, "plan-2": 0.7})
    context: dict = {}

    best = await Orchestrator._select_best_plan(orchestrator, "deploy service", context, {}, 3)

    assert best is plans[1]
    assert context["plan_selection"] == {
        "best_score": 0.9,
        "rejected_candidates": [{"plan_id": "plan-2", "score": 0.7}, {"plan_id": "plan-0", "score": 0.5}],
    }


@pytest.mark.asyncio
async def test_a_failed_candidate_is_skipped():
    survivor = _make_plan("plan-1")
    orchestrator = _planner([RuntimeError("llm down"), survivor], {"plan-1": 0.4})

    assert await Orchestrator._select_best_plan(orchestrator, "goal", {}, {}, 2) is survivor


@pytest.mark.asyncio
async def test_no_candidate_gives_the_simple_plan():
    orchestrator = _planner([RuntimeError("llm down")] * 2, {})

    best = await Orchestrator._select_best_plan(orchestrator, "goal", {}, {}, 2)

    assert best is orchestrator._strategy_planner.create_simple_workflow_plan.return_value
    orchestrator._strategy_planner.create_simple_workflow_plan.assert_called_once_with("goal")


# ---------------------------------------------------------------------------
# The config flag gates the best-of-N path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_flag_chooses_single_or_best_of_n(monkeypatch, enabled):
    """Flag off (the default): one plan and no judge. Flag on: the configured number of candidates."""
    monkeypatch.setattr(ssot_config, "PLAN_BEST_OF_N_ENABLED", enabled)
    monkeypatch.setattr(ssot_config, "PLAN_BEST_OF_N_COUNT", 3)
    plan = _make_plan("plan-1")
    orchestrator = SimpleNamespace(
        _fetch_planning_context=AsyncMock(return_value={}),
        _generate_single_plan=AsyncMock(return_value=plan),
        _select_best_plan=AsyncMock(return_value=plan),
        _strategy_planner=MagicMock(),
        active_workflows={},
    )

    assert await Orchestrator.create_workflow_plan(orchestrator, "goal") is plan

    assert orchestrator._generate_single_plan.await_count == (0 if enabled else 1)
    assert orchestrator._select_best_plan.await_count == (1 if enabled else 0)
    if enabled:
        assert orchestrator._select_best_plan.await_args.args[-1] == 3


def test_ssot_config_constants_exist():
    """PLAN_BEST_OF_N_ENABLED and PLAN_BEST_OF_N_COUNT must exist in ssot_config."""
    from autobot_shared import ssot_config

    assert hasattr(ssot_config, "PLAN_BEST_OF_N_ENABLED"), "PLAN_BEST_OF_N_ENABLED missing"
    assert hasattr(ssot_config, "PLAN_BEST_OF_N_COUNT"), "PLAN_BEST_OF_N_COUNT missing"
    # Default must be OFF.
    import importlib
    import os

    os.environ.pop("AUTOBOT_PLAN_BEST_OF_N_ENABLED", None)
    importlib.reload(ssot_config)
    assert ssot_config.PLAN_BEST_OF_N_ENABLED is False, "Flag must default to False"
    # Count must be within [2, 5].
    assert 2 <= ssot_config.PLAN_BEST_OF_N_COUNT <= 5


def test_ssot_config_count_clamped():
    """PLAN_BEST_OF_N_COUNT is clamped to [2, 5]."""
    import importlib
    import os

    os.environ["AUTOBOT_PLAN_BEST_OF_N_COUNT"] = "99"
    from autobot_shared import ssot_config

    importlib.reload(ssot_config)
    assert ssot_config.PLAN_BEST_OF_N_COUNT == 5, "Count must be clamped to max 5"

    os.environ["AUTOBOT_PLAN_BEST_OF_N_COUNT"] = "0"
    importlib.reload(ssot_config)
    assert ssot_config.PLAN_BEST_OF_N_COUNT == 2, "Count must be clamped to min 2"

    os.environ.pop("AUTOBOT_PLAN_BEST_OF_N_COUNT", None)
    importlib.reload(ssot_config)
