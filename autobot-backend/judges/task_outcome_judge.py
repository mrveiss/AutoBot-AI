# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Task Outcome Judge (Issue #930)

LLM-based evaluator that scores task outputs for correctness, completeness,
and efficiency. Stores outcomes in Redis for pattern learning.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import utc_timestamp
from judges import ERROR_MODEL_SENTINEL, BaseLLMJudge, JudgmentDimension, JudgmentResult

logger = get_logger(__name__)

# GH#11071: outcome keys are tenant-scoped so one org's task history can never be
# read into another org's learning/plan. Empty tenant_id fails closed (the Redis
# read/write is skipped) rather than touching a shared cross-tenant bucket.
REDIS_OUTCOMES_KEY = "task:outcomes:{tenant_id}:{task_type}"
REDIS_OUTCOMES_TTL = 60 * 60 * 24 * 30  # 30 days
MAX_OUTCOMES_PER_TYPE = 100


def _scoped_tenant(tenant_id: str, op: str) -> str | None:
    """Return the normalized tenant_id, or None (fail-closed) when empty (GH#11071)."""
    tid = (tenant_id or "").strip()
    if not tid:
        logger.warning("TaskOutcomeJudge.%s: empty tenant_id — skipping (fail-closed, GH#11071)", op)
        return None
    return tid


def _task_type_helpers():
    """Lazily import the shared normalize/allowlist helpers (GH#11534).

    Imported at call time (not module load) so the judge never pulls the ``agents``
    package init into its own import — keeping learner + judge in agreement on the
    task_type vocabulary without risking an import cycle.
    """
    from agents.task_pattern_learner import enforce_key_cap, normalize_task_type

    return normalize_task_type, enforce_key_cap


@dataclass
class TaskOutcomeRecord:
    """Record of a single task outcome evaluation."""

    task_type: str
    goal: str
    output_summary: str
    strategy_used: str
    score: float
    rationale: str
    timestamp: str = field(default_factory=utc_timestamp)


class TaskOutcomeJudge(BaseLLMJudge):
    """
    Scores task outputs using LLM evaluation on accuracy, completeness,
    and efficiency. Persists results to Redis for pattern learning.
    """

    def __init__(self, llm_interface=None):
        """Initialize with task_outcome judge type."""
        super().__init__("task_outcome", llm_interface)
        self._redis_client = None

    async def _get_redis(self):
        """Lazily initialize Redis client."""
        if self._redis_client is None:
            from autobot_shared.redis_client import get_async_redis_client

            self._redis_client = await get_async_redis_client(database="main")
        return self._redis_client

    async def evaluate_task_outcome(
        self,
        task_type: str,
        goal: str,
        output: str,
        strategy_used: str = "default",
        tenant_id: str = "",
    ) -> JudgmentResult:
        """Evaluate quality of a task output and persist to Redis.

        Args:
            task_type: Category/type of the task (e.g. "code_generation")
            goal: The original task goal/objective
            output: The task's actual output
            strategy_used: Description of the strategy/approach used
            tenant_id: Owning tenant — persistence is scoped to it (GH#11071).
                The judgment result is always returned (used for plan scoring)
                even when tenant_id is empty; only the Redis write is skipped.

        Returns:
            JudgmentResult with quality assessment
        """
        criteria = [
            JudgmentDimension.ACCURACY,
            JudgmentDimension.COMPLETENESS,
            JudgmentDimension.EFFICIENCY,
        ]
        context = {
            "task_type": task_type,
            "goal": goal,
            "strategy_used": strategy_used,
        }
        result = await self.make_judgment(
            subject={"goal": goal, "output": output},
            criteria=criteria,
            context=context,
        )
        await self._persist_outcome(task_type, goal, output, strategy_used, result, tenant_id)
        return result

    async def _persist_outcome(
        self,
        task_type: str,
        goal: str,
        output: str,
        strategy_used: str,
        result: JudgmentResult,
        tenant_id: str = "",
    ) -> None:
        """Store outcome in Redis list (scoped to *tenant_id*), keeping the last MAX_OUTCOMES_PER_TYPE."""
        if result.llm_model_used == ERROR_MODEL_SENTINEL:
            return  # a judgment that failed is not an outcome scored 0.0 (#24549)
        tid = _scoped_tenant(tenant_id, "_persist_outcome")
        if tid is None:
            return
        try:
            redis = await self._get_redis()
            # GH#11534: normalize + allowlist so the judge and TaskPatternLearner
            # agree on the key, then cap distinct task_type keys per tenant.
            normalize_task_type, enforce_key_cap = _task_type_helpers()
            task_type = normalize_task_type(task_type)
            task_type = await enforce_key_cap(redis, f"task:outcomes:{tid}:", task_type)
            key = REDIS_OUTCOMES_KEY.format(tenant_id=tid, task_type=task_type)
            record = TaskOutcomeRecord(
                task_type=task_type,
                goal=goal[:200],
                output_summary=output[:500],
                strategy_used=strategy_used,
                score=result.overall_score,
                rationale=result.reasoning[:300],
            )
            await redis.lpush(key, json.dumps(record.__dict__))
            await redis.ltrim(key, 0, MAX_OUTCOMES_PER_TYPE - 1)
            await redis.expire(key, REDIS_OUTCOMES_TTL)
        except Exception as exc:
            logger.warning("Failed to persist task outcome: %s", exc)

    async def get_outcomes(self, task_type: str, limit: int = 20, tenant_id: str = "") -> List[TaskOutcomeRecord]:
        """Retrieve recent outcomes for a task type from Redis, scoped to *tenant_id* (GH#11071).

        Args:
            task_type: Task category to retrieve outcomes for
            limit: Maximum number of outcomes to return
            tenant_id: Owning tenant; empty fails closed (returns []).

        Returns:
            List of TaskOutcomeRecord sorted newest-first
        """
        tid = _scoped_tenant(tenant_id, "get_outcomes")
        if tid is None:
            return []
        try:
            redis = await self._get_redis()
            # GH#11534: normalize so reads resolve the same key the write path used.
            normalize_task_type, _ = _task_type_helpers()
            key = REDIS_OUTCOMES_KEY.format(tenant_id=tid, task_type=normalize_task_type(task_type))
            raw = await redis.lrange(key, 0, limit - 1)
            return [TaskOutcomeRecord(**json.loads(r)) for r in raw]
        except Exception as exc:
            logger.warning("Failed to retrieve task outcomes: %s", exc)
            return []

    async def clear_outcomes(self, task_type: str, tenant_id: str = "") -> None:
        """Clear all stored outcomes for a task type, scoped to *tenant_id* (GH#11071)."""
        tid = _scoped_tenant(tenant_id, "clear_outcomes")
        if tid is None:
            return
        try:
            redis = await self._get_redis()
            # GH#11534: normalize so the cleared key matches the write path's key.
            normalize_task_type, _ = _task_type_helpers()
            key = REDIS_OUTCOMES_KEY.format(tenant_id=tid, task_type=normalize_task_type(task_type))
            await redis.delete(key)
        except Exception as exc:
            logger.warning("Failed to clear task outcomes: %s", exc)

    async def _prepare_judgment_prompt(
        self,
        subject: Any,
        criteria: List[JudgmentDimension],
        context: Dict[str, Any],
        alternatives=None,
        **kwargs,
    ) -> str:
        """Build evaluation prompt for task outcome assessment."""
        goal = context.get("goal", "")
        task_type = context.get("task_type", "unknown")
        strategy = context.get("strategy_used", "default")
        output = subject.get("output", "") if isinstance(subject, dict) else str(subject)
        return (
            f"Evaluate the quality of this task output.\n\n"
            f"TASK TYPE: {task_type}\n"
            f"GOAL: {goal}\n"
            f"STRATEGY USED: {strategy}\n\n"
            f"TASK OUTPUT:\n{output}\n\n"
            f"Evaluate on three dimensions (score 0.0-1.0 each):\n"
            f"1. ACCURACY: Did the output correctly address the goal?\n"
            f"2. COMPLETENESS: Was the output thorough and complete?\n"
            f"3. EFFICIENCY: Was the approach direct and not over-engineered?\n\n"
            f"Return JSON with: overall_score, recommendation "
            f"(APPROVE/REJECT/CONDITIONAL/REVISE), confidence, reasoning, "
            f"criterion_scores, improvement_suggestions."
        )

    def _get_system_prompt(self) -> str:
        """System prompt specialized for task outcome evaluation."""
        return (
            "You are an expert AI judge that evaluates task outputs for quality. "
            "Score each task on accuracy (did it meet the goal?), "
            "completeness (was it thorough?), and efficiency (lean and direct?). "
            "Be concise and objective. Return structured JSON with all required fields."
        )
