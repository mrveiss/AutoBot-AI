# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The approver is told about each step that will not run because a step it needs did not (#17979)."""

from types import SimpleNamespace

from services.workflow_automation.messaging import unmet_prerequisite_notice
from services.workflow_automation.models import WorkflowStepStatus


def test_the_notice_names_the_step_and_what_it_waited_for():
    steps = [
        SimpleNamespace(step_id="step_1", description="fetch", status=WorkflowStepStatus.SKIPPED, dependencies=[]),
        SimpleNamespace(step_id="step_2", description="sum", status=None, dependencies=["step_1"]),
    ]
    workflow = SimpleNamespace(workflow_id="w", steps=steps)

    notice = unmet_prerequisite_notice(workflow, steps[1])

    assert (notice["type"], notice["step_id"]) == ("step_rejected_by_judge", "step_2")
    assert notice["reason"] == "step_2 (sum) needs step_1 (fetch), which did not complete"
