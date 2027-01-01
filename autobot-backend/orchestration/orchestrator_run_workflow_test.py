# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``Orchestrator.run_workflow`` answers a request with the outcome and counts it (#22933).

It is the one entry point for a request since the deprecated ``process_user_request`` was removed.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import orchestrator
from orchestrator import Orchestrator


def _owner(execute: AsyncMock) -> SimpleNamespace:
    return SimpleNamespace(
        create_workflow_plan=AsyncMock(return_value="plan"),
        _runner=SimpleNamespace(execute_workflow=execute),
        workflow_metrics={"total_workflows": 0, "successful_workflows": 0, "average_execution_time": 0.0},
        knowledge_extraction_enabled=False,
        workflow_documentation={},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("success", "status", "successful"), [(True, "completed", 1), (False, "failed", 0)])
async def test_run_workflow_reports_and_counts_the_outcome(monkeypatch, success, status, successful):
    monkeypatch.setattr(orchestrator, "WorkflowMemory", MagicMock())
    owner = _owner(AsyncMock(return_value={"success": success, "results": {"agent-a": 1}}))

    answer = await Orchestrator.run_workflow(owner, "hello world", auto_document=False)

    assert (answer["status"], answer["agents_involved"]) == (status, ["agent-a"])
    owner._runner.execute_workflow.assert_awaited_once_with("plan")
    assert (owner.workflow_metrics["total_workflows"], owner.workflow_metrics["successful_workflows"]) == (
        1,
        successful,
    )


@pytest.mark.asyncio
async def test_run_workflow_answers_failed_when_the_run_raises(monkeypatch):
    monkeypatch.setattr(orchestrator, "WorkflowMemory", MagicMock())
    owner = _owner(AsyncMock(side_effect=RuntimeError("boom")))

    answer = await Orchestrator.run_workflow(owner, "hello world", auto_document=False)

    assert answer["status"] == "failed"
