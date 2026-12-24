# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A human-initiated hire records ``budget.provisioned`` as that human, never the system (#22643)."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.services import agent_hire_service, approval_hooks
from llc.services.agent_hire_service import HirePayload, insert_hired_agent

_HIRE = HirePayload(
    agent_id="hired-1",
    agent_name="Hired",
    org_role="engineer",
    adapter_config={},
    model="m",
    instructions_file_path="i.md",
)


def _session() -> AsyncMock:
    session = AsyncMock()
    session.add = MagicMock()
    return session


async def _provision_kwargs(**kwargs) -> dict:
    budget = MagicMock()
    budget.provision_budget = AsyncMock()
    with patch.object(agent_hire_service, "get_budget_service", return_value=budget):
        await insert_hired_agent(_session(), uuid.uuid4(), _HIRE, **kwargs)
    return budget.provision_budget.await_args.kwargs


@pytest.mark.asyncio
async def test_insert_hired_agent_passes_the_human_to_provision_budget():
    human = uuid.uuid4()
    assert (await _provision_kwargs(actor_user_id=human))["actor_user_id"] == str(human)


@pytest.mark.asyncio
async def test_insert_hired_agent_without_a_human_records_the_system():
    assert (await _provision_kwargs())["actor_user_id"] is None


@pytest.mark.asyncio
async def test_a_direct_hire_names_the_requesting_user():
    from llc.api.agent_hires import _insert_direct_hire  # noqa: PLC0415

    human = uuid.uuid4()
    with (
        patch("llc.api.agent_hires.insert_hired_agent", AsyncMock(return_value=uuid.uuid4())) as insert,
        patch("llc.api.agent_hires.record_direct_hire", AsyncMock()),
    ):
        await _insert_direct_hire(_session(), uuid.uuid4(), _HIRE, human)
    assert insert.await_args.kwargs["actor_user_id"] == human


@pytest.mark.asyncio
async def test_an_approved_hire_names_the_approver():
    approver = uuid.uuid4()
    approval = SimpleNamespace(id=uuid.uuid4(), company_id=uuid.uuid4(), context=_HIRE.model_dump(mode="json"))
    with (
        patch.object(approval_hooks, "_require_manager_still_here", AsyncMock()),
        patch.object(approval_hooks, "insert_hired_agent", AsyncMock(return_value=uuid.uuid4())) as insert,
        patch.object(approval_hooks, "_activity_log", MagicMock(record=AsyncMock())),
    ):
        await approval_hooks._hire_approved(_session(), approval, approver)
    assert insert.await_args.kwargs["actor_user_id"] == approver
