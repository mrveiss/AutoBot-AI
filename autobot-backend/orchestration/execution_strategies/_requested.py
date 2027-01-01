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


def apply_requested_strategy(plan: WorkflowPlan, topological_sort: Callable) -> None:
    """Set ``plan.strategy`` to the requested one, or keep the planner's and say why.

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
    reason = None if asked == planned else _refusal(plan, asked, topological_sort)
    plan.strategy = planned if reason else asked
    if unreadable:
        reason = None if asked == ExecutionStrategy.SEQUENTIAL else "dependencies_not_understood"
        plan.strategy = ExecutionStrategy.SEQUENTIAL
    plan.metadata["strategy_request"] = {"asked": asked.value, "used": plan.strategy.value, "reason": reason}
    if reason:
        logger.info("Plan %s keeps strategy %s, not %s: %s", plan.plan_id, planned.value, asked.value, reason)


def with_strategy_report(result: Dict[str, Any], plan: WorkflowPlan) -> Dict[str, Any]:
    """*result* with what became of the requested strategy, when a request named one and the plan ran."""
    if "strategy_request" in plan.metadata:
        result["strategy_request"] = plan.metadata["strategy_request"]
    return result
