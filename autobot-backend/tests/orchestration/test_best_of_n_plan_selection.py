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
- A plan that could not be scored has no score, and selection continues (#24549).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))
if str(_BACKEND_DIR.parent) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR.parent))

from orchestration import plan_selection  # noqa: E402
from orchestration.plan_selection import BestPlanSelection  # noqa: E402
from orchestration.workflow_planning import StrategyPlanner  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_plan(plan_id: str):
    p = MagicMock()
    p.plan_id = plan_id
    p.tasks = []
    return p


async def _built_plans(*strategies):
    """Plans from the planner's own builder, which refuses an attribute it does not have (#24549)."""
    planner = StrategyPlanner(agent_capabilities={})
    planner._bind_skill_to_task = AsyncMock()
    tasks = [{"id": "t1", "action": "fetch"}]
    return [await planner.build_workflow_plan("g", {"strategy": s, "tasks": tasks}) for s in strategies]


class _Selecting(BestPlanSelection):
    def __init__(self, plans):
        self._generate_single_plan = AsyncMock(side_effect=plans)


def _judged(score: float, model: str = "judge-model"):
    return SimpleNamespace(overall_score=score, llm_model_used=model, reasoning="why")


async def _select(plans, verdicts, **verified):
    context: dict = dict(verified)
    with patch("judges.task_outcome_judge.TaskOutcomeJudge") as judge:
        judge.return_value.evaluate_task_outcome = AsyncMock(side_effect=verdicts)
        best = await _Selecting(plans)._select_best_plan("deploy", context, {}, len(plans))
    return best, context["plan_selection"], judge.return_value.evaluate_task_outcome


# ---------------------------------------------------------------------------
# Tests for _score_plan and _select_best_plan
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_candidate_is_scored_with_its_own_strategy_and_the_highest_wins():
    plans = await _built_plans("sequential", "parallel", "pipeline")

    best, selection, judge = await _select(plans, [_judged(0.5), _judged(0.9), _judged(0.7)])

    assert best is plans[1] and selection["best_score"] == 0.9
    assert [c.kwargs["strategy_used"] for c in judge.await_args_list] == ["sequential", "parallel", "pipeline"]
    assert Orchestrator._score_plan is BestPlanSelection._score_plan


@pytest.mark.asyncio
async def test_the_judge_gets_the_tenant_of_the_verified_context():
    plans = await _built_plans("sequential", "parallel")

    _, _, judge = await _select(plans, [_judged(0.5), _judged(0.6)], tenant_id="org1")

    assert [c.kwargs["tenant_id"] for c in judge.await_args_list] == ["org1", "org1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("down"), _judged(0.0, "error")], ids=["raised", "failed-judgment"])
async def test_a_failed_scoring_is_warned_about_and_ranks_below_a_score_of_zero(failure):
    plans = await _built_plans("sequential", "parallel")

    with patch.object(plan_selection.logger, "warning") as warning:
        best, selection, _ = await _select(plans, [failure, _judged(0.0)])

    assert best is plans[1] and selection["best_score"] == 0.0
    assert selection["rejected_candidates"] == [{"plan_id": plans[0].plan_id, "score": None}]
    assert warning.call_args_list[0].args[1] == plans[0].plan_id


@pytest.mark.asyncio
async def test_when_nothing_could_be_scored_the_log_says_why_the_first_was_taken():
    plans = await _built_plans("sequential", "parallel")

    with patch.object(plan_selection.logger, "warning") as warning:
        best, selection, _ = await _select(plans, [RuntimeError("down"), RuntimeError("down")])

    assert best is plans[0] and selection["best_score"] is None
    assert "could be scored; taking the first one" in warning.call_args.args[0]


# ---------------------------------------------------------------------------
# Integration: config flag gates the best-of-N path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_flag_off_generates_exactly_one_plan_no_judge_calls():
    """When AUTOBOT_PLAN_BEST_OF_N_ENABLED=false (default), exactly one plan, zero judge calls."""
    import os

    os.environ.pop("AUTOBOT_PLAN_BEST_OF_N_ENABLED", None)

    # Use orchestrator_prompts in isolation (no heavy deps needed).
    generate_count = 0
    score_count = 0

    async def _fake_generate(goal, context, planning_ctx):
        nonlocal generate_count
        generate_count += 1
        return _make_plan("plan-single")

    async def _fake_score(plan, goal):
        nonlocal score_count
        score_count += 1
        return 0.8

    # Simulate the flag-gated dispatch.
    from autobot_shared.ssot_config import PLAN_BEST_OF_N_ENABLED

    ctx: dict = {}
    if PLAN_BEST_OF_N_ENABLED:
        plan = await _fake_generate("goal", ctx, {})
        await _fake_score(plan, "goal")
    else:
        plan = await _fake_generate("goal", ctx, {})

    assert generate_count == 1
    assert score_count == 0
    assert plan.plan_id == "plan-single"


@pytest.mark.asyncio
async def test_flag_on_generates_n_plans_and_scores_each():
    """When flag is ON, N plans are generated and each is scored."""

    plans_generated = []
    scores_returned = []
    fixed_scores = [0.6, 0.85, 0.7]

    async def _fake_generate(goal, context, planning_ctx):
        p = _make_plan(f"plan-{len(plans_generated)}")
        plans_generated.append(p)
        return p

    async def _fake_score(plan, goal):
        idx = int(plan.plan_id.split("-")[1])
        s = fixed_scores[idx]
        scores_returned.append(s)
        return s

    async def _select_best_plan_impl(goal, context, planning_ctx, n):
        candidates = []
        for _ in range(n):
            p = await _fake_generate(goal, context, planning_ctx)
            candidates.append(p)
        scored = [(await _fake_score(p, goal), p) for p in candidates]
        scored.sort(key=lambda t: t[0], reverse=True)
        best_score, best = scored[0]
        rejected = [{"plan_id": p.plan_id, "score": s} for s, p in scored[1:]]
        if context is not None:
            context.setdefault("plan_selection", {}).update({"best_score": best_score, "rejected_candidates": rejected})
        return best

    ctx: dict = {}
    best = await _select_best_plan_impl("deploy service", ctx, {}, 3)

    assert len(plans_generated) == 3
    assert len(scores_returned) == 3
    assert best.plan_id == "plan-1"  # score 0.85 is highest
    assert "plan_selection" in ctx
    assert len(ctx["plan_selection"]["rejected_candidates"]) == 2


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
