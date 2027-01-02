# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""With no Redis client the state machine says so, and nothing reads as saved (#15012)."""

from unittest.mock import AsyncMock, patch

import pytest

from .executor import WorkflowExecutor
from .models import ActiveWorkflow
from .state_machine import (
    AutomationWorkflowState,
    AutomationWorkflowStateMachine,
    WorkflowPhase,
    WorkflowStateStoreUnavailable,
)

UNAVAILABLE = "workflow state store is unavailable"


@pytest.fixture(autouse=True)
def _no_redis():
    with patch("autobot_shared.redis_mixin.get_async_redis_client", AsyncMock(return_value=None)):
        yield


@pytest.mark.parametrize(
    "call",
    [
        lambda sm: sm.create("wf"),
        lambda sm: sm.load("wf"),
        lambda sm: sm.delete("wf"),
    ],
    ids=["create", "load", "delete"],
)
@pytest.mark.asyncio
async def test_each_store_access_names_what_is_unavailable(call):
    with pytest.raises(WorkflowStateStoreUnavailable, match=UNAVAILABLE):
        await call(AutomationWorkflowStateMachine())


@pytest.mark.asyncio
async def test_a_transition_that_was_not_saved_leaves_the_state_as_it_was():
    state = AutomationWorkflowState(workflow_id="wf")
    before = state.model_dump()

    with pytest.raises(WorkflowStateStoreUnavailable, match=UNAVAILABLE):
        await AutomationWorkflowStateMachine().transition(
            state, WorkflowPhase.COMPLETE.value, step_id="one", error="late"
        )

    assert state.model_dump() == before


@pytest.mark.asyncio
async def test_a_workflow_whose_state_cannot_be_saved_is_not_marked_started():
    workflow = ActiveWorkflow(workflow_id="wf", name="n", description="d", session_id="s", steps=[])
    messenger = AsyncMock()

    with pytest.raises(WorkflowStateStoreUnavailable, match=UNAVAILABLE):
        await WorkflowExecutor(messenger).start_execution(workflow, {"wf": workflow})

    assert workflow.started_at is None and workflow.phase is None
    messenger.send_message.assert_not_awaited()
