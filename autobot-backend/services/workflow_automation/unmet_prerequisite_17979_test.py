# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The approver is told what of a chat plan's order will not be, or was not, as planned (#17979)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from services.workflow_automation.executor import WorkflowExecutor
from services.workflow_automation.manager import WorkflowAutomationManager
from services.workflow_automation.messaging import unmet_prerequisite_notice
from services.workflow_automation.models import ActiveWorkflow, PlanApprovalMode, WorkflowStep, WorkflowStepStatus


def test_the_notice_names_the_step_and_what_it_waited_for():
    steps = [
        SimpleNamespace(step_id="step_1", description="fetch", status=WorkflowStepStatus.SKIPPED, dependencies=[]),
        SimpleNamespace(step_id="step_2", description="sum", status=None, dependencies=["step_1"]),
    ]
    workflow = SimpleNamespace(workflow_id="w", steps=steps)

    notice = unmet_prerequisite_notice(workflow, steps[1])

    assert (notice["type"], notice["step_id"]) == ("step_rejected_by_judge", "step_2")
    assert notice["reason"] == "step_2 (sum) needs step_1 (fetch), which did not complete"


async def test_the_executor_announces_and_notifies_once_each_for_a_step_it_skips():
    messenger = SimpleNamespace(send_message=AsyncMock())
    executor = WorkflowExecutor(messenger)
    executor._complete_workflow = AsyncMock()
    executor.live.announce = MagicMock()
    steps = [
        WorkflowStep(step_id="step_1", command="ls", description="fetch", status=WorkflowStepStatus.SKIPPED),
        WorkflowStep(step_id="step_2", command="ls", description="sum", dependencies=["step_1"]),
    ]
    workflow = ActiveWorkflow("w", "n", "d", "session", steps, current_step_index=1)

    await executor.process_next_step(workflow, {})

    messenger.send_message.assert_awaited_once_with("session", unmet_prerequisite_notice(workflow, steps[1]))
    executor.live.announce.assert_called_once_with(workflow, "workflow_approval", steps[1])
    assert steps[1].status == WorkflowStepStatus.SKIPPED


def _task(task_id, command=None, needs=()):
    inputs = {"command": command} if command else {}
    return SimpleNamespace(task_id=task_id, action=f"do {task_id}", inputs=inputs, dependencies=list(needs))


async def test_a_chat_plan_keeps_its_order_says_what_is_missing_and_leaves_the_planner():
    tasks = [_task("a", "ls"), _task("b", needs=["a"]), _task("c", "pwd", needs=["b"])]
    coded = [{"code": "unreadable_reference", "task_id": "b", "reference": "x"}]
    metadata = {"unreadable_dependencies": ["task 2: 'x'"], "unreadable_dependency_details": coded}
    plan = SimpleNamespace(plan_id="p", tasks=tasks, metadata=metadata)
    manager = WorkflowAutomationManager()
    manager.orchestrator = SimpleNamespace(
        create_workflow_plan=AsyncMock(return_value=plan), active_workflows={"p": plan}
    )

    workflow = manager.active_workflows[await manager.create_workflow_from_chat_request("g", "session", "u-alice")]

    assert manager.orchestrator.active_workflows == {}
    assert [step.dependencies for step in workflow.steps] == [[], ["step_1"]]
    presented = manager.executor._create_approval_request(workflow, PlanApprovalMode.FULL_PLAN_APPROVAL, 300)
    assert presented.to_presentation_dict()["order_warnings"] == [
        {"code": "prerequisite_not_offered", "step_id": "step_2", "prerequisite": "do b"},
        {
            "code": "dependencies_not_understood",
            "details": [{"code": "unreadable_reference", "name": "do b", "reference": "x"}],
        },
    ]
