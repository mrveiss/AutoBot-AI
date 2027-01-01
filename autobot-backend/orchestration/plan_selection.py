# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Best of several candidate plans (#10583).

A candidate that could not be scored has no score. That is not a score of 0.0,
which is a judged plan that is no good (#24549).
"""

from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger

from .types import WorkflowPlan

logger = get_logger(__name__)


class BestPlanSelection:
    """The orchestrator's sampling of N plans; the host generates them."""

    _generate_single_plan: Any
    _strategy_planner: Any

    async def _score_plan(self, plan: WorkflowPlan, goal: str, tenant_id: str) -> float | None:
        """Score a candidate plan with TaskOutcomeJudge; None when it could not be scored."""
        try:
            from judges import ERROR_MODEL_SENTINEL
            from judges.task_outcome_judge import TaskOutcomeJudge

            # GH#11071: the outcome is stored for this tenant only, and not at all
            # without one; the score is returned either way.
            result = await TaskOutcomeJudge().evaluate_task_outcome(
                task_type="planning",
                goal=goal,
                output=str(plan.tasks),
                strategy_used=plan.strategy.value,
                tenant_id=tenant_id,
            )
            if result.llm_model_used != ERROR_MODEL_SENTINEL:
                return result.overall_score
            logger.warning("Plan %s could not be scored: %s", plan.plan_id, result.reasoning)
        except Exception as exc:
            logger.warning("Plan %s could not be scored: %s", plan.plan_id, exc)
        return None

    async def _select_best_plan(
        self,
        goal: str,
        context: Dict[str, Any] | None,
        planning_ctx: Dict[str, Any],
        n: int,
    ) -> WorkflowPlan:
        """Sample N candidate plans, score each, return the top-ranked (#10583).

        Rejected candidates and their scores are recorded in the trajectory
        context for explainability.  Scoring uses TaskOutcomeJudge directly —
        no parallel scorer is introduced.
        """
        candidates: List[WorkflowPlan] = []
        for i in range(n):
            try:
                candidates.append(await self._generate_single_plan(goal, context, planning_ctx))
            except Exception as exc:
                logger.warning("Candidate plan %d/%d generation failed: %s", i + 1, n, exc)

        if not candidates:
            return self._strategy_planner.create_simple_workflow_plan(goal)

        # From the verified context: the plans are stamped with it only after this choice.
        tenant_id = str((context or {}).get("tenant_id") or "")
        scored = [(await self._score_plan(plan, goal, tenant_id), plan) for plan in candidates]
        # Highest first, unscored after every scored one; ties keep the order they came in.
        scored.sort(key=lambda t: (t[0] is None, -(t[0] or 0.0)))
        best_score, best = scored[0]
        if best_score is None:
            logger.warning("No candidate plan could be scored; taking the first one for that reason: %s", best.plan_id)
        rejected = [{"plan_id": p.plan_id, "score": s} for s, p in scored[1:]]
        logger.info(
            "best-of-%d plan selection: best_plan=%s score=%s rejected=%s", n, best.plan_id, best_score, rejected
        )
        # Record rejected candidates on context for trajectory explainability.
        if context is not None:
            context.setdefault("plan_selection", {}).update({"best_score": best_score, "rejected_candidates": rejected})
        return best
