# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a run follows the strategy its request names (#24522).

The planner picks tasks and strategy together. A request may name another one,
and it is followed only where every task still waits for what it depends on:

- sequential and adaptive start a task once its dependencies completed;
- parallel does the same;
- pipeline runs stages in dependency order, but also runs the dependents of an
  optional task that failed, and everything at once when the order cannot be
  resolved;
- collaborative starts every task at once.

Only sequential reads ``dependencies_graph``; the others read each task's own list.
"""

from typing import Any, Callable, Dict, Set

from autobot_shared.logging_manager import get_logger
from autobot_shared.workflow import ExecutionStrategy
from exceptions import WorkflowValidationError

from ..plan_dependencies import UNREADABLE_DEPENDENCIES
from ..types import WorkflowPlan

logger = get_logger(__name__)


def _unresolvable(plan: WorkflowPlan, needs: Dict[str, Set[str]], topological_sort: Callable) -> bool:
    """A dependency outside the plan, or a cycle: no order satisfies the plan."""
    if any(dep not in needs for deps in needs.values() for dep in deps):
        return True
    try:
        topological_sort(plan.tasks, plan.dependencies_graph)
    except WorkflowValidationError:
        return True
    return False


def _refusal(plan: WorkflowPlan, asked: ExecutionStrategy, topological_sort: Callable) -> str | None:
    """Why *asked* would run this plan's tasks out of order, as a fixed code; None when it would not."""
    graph = plan.dependencies_graph
    needs = {t.task_id: {*t.dependencies, *graph.get(t.task_id, [])} for t in plan.tasks}
    if not any(needs.values()):
        return None
    if asked == ExecutionStrategy.COLLABORATIVE:
        return "collaborative_ignores_dependencies"
    if _unresolvable(plan, needs, topological_sort):
        return "dependencies_unresolvable"
    if asked == ExecutionStrategy.SEQUENTIAL:
        return None
    if any(needs[t.task_id] - set(t.dependencies) for t in plan.tasks):
        return "dependencies_not_declared_on_tasks"
    optional = {t.task_id for t in plan.tasks if t.metadata.get("optional", False)}
    if asked == ExecutionStrategy.PIPELINE and any(deps & optional for deps in needs.values()):
        return "pipeline_runs_dependents_of_a_failed_task"
    return None


def _safe_choice(plan: WorkflowPlan, planned: ExecutionStrategy, topological_sort: Callable) -> ExecutionStrategy:
    """The planner's strategy, unless that one would run this plan out of order too."""
    return ExecutionStrategy.SEQUENTIAL if _refusal(plan, planned, topological_sort) else planned


def _gives_up_sequence(plan: WorkflowPlan, planned: ExecutionStrategy, asked: ExecutionStrategy) -> bool:
    """A planned one-after-another run with nothing declared, replaced by another strategy.

    What the person gives up: later tasks no longer wait for the earlier ones, get
    their results as context, or stop when a required one fails.
    """
    sequence = planned == ExecutionStrategy.SEQUENTIAL and len(plan.tasks) > 1
    declared = any(t.dependencies for t in plan.tasks) or any(plan.dependencies_graph.values())
    return sequence and asked != ExecutionStrategy.SEQUENTIAL and not declared


def apply_requested_strategy(plan: WorkflowPlan, topological_sort: Callable) -> None:
    """Set ``plan.strategy`` to the requested one where no task would run too early, and report it.

    Judged again for every plan that runs, so a re-plan with other dependencies
    cannot inherit a strategy that only suited the plan before it.
    """
    requested = plan.metadata.get("requested_strategy")
    unreadable = bool(plan.metadata.get(UNREADABLE_DEPENDENCIES))
    if not requested:
        if unreadable:  # what waits for what is unknown: one at a time (#17979)
            plan.strategy = ExecutionStrategy.SEQUENTIAL
        return
    asked = ExecutionStrategy(requested)
    planned = ExecutionStrategy(plan.metadata.setdefault("planned_strategy", plan.strategy.value))
    if unreadable:
        reason = None if asked == ExecutionStrategy.SEQUENTIAL else "dependencies_not_understood"
        plan.strategy = ExecutionStrategy.SEQUENTIAL
    else:
        reason = _refusal(plan, asked, topological_sort)
        plan.strategy = _safe_choice(plan, planned, topological_sort) if reason else asked
    report = {"asked": asked.value, "used": plan.strategy.value, "reason": reason}
    if not reason and not unreadable and _gives_up_sequence(plan, planned, asked):
        report["gives_up"] = "planned_sequence"
    plan.metadata["strategy_request"] = report
    if reason:
        logger.info("Plan %s runs %s, not %s: %s", plan.plan_id, plan.strategy.value, asked.value, reason)


def with_strategy_report(result: Dict[str, Any], plan: WorkflowPlan) -> Dict[str, Any]:
    """*result* with what a person is to be told about the plan's order.

    What became of a named strategy, and what of the planner's dependencies
    could not be understood (#17979).
    """
    if "strategy_request" in plan.metadata:
        result["strategy_request"] = plan.metadata["strategy_request"]
    if unreadable := plan.metadata.get(UNREADABLE_DEPENDENCIES):
        result["dependencies_not_understood"] = unreadable
    return result


class StrategyRequestJudge:
    """The orchestrator's way to the rule, for a plan that is shown before it runs (#24544)."""

    _strategy_planner: Any
    active_workflows: Dict[str, WorkflowPlan]

    def judge_requested_strategy(self, plan: WorkflowPlan, requested: str | None) -> Dict[str, Any]:
        """Apply the rule execution applies and return its report; the request stays on the plan.

        Only a blocked plan can still run, by resume, so no other shown plan stays active.
        """
        plan.metadata["requested_strategy"] = requested
        apply_requested_strategy(plan, self._strategy_planner.topological_sort_tasks)
        if plan.status != "blocked":
            self.active_workflows.pop(plan.plan_id, None)
        return with_strategy_report({}, plan)
