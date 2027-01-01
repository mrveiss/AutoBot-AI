# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Targeted tests for MVA-1017 gap fixes (GH#8479 #8478 #8476 #8474 #8462 #8461 #8493)."""

import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Response

from llc.adapters.autobot_agent_adapter import AutoBotAgentAdapter
from llc.api import budget as budget_api
from llc.api import budget_limit_update
from llc.models.budget import LLCAgentBudget
from llc.tests.test_autobot_agent_adapter import _FAKE_AGENT_PATH

PLATFORM_ADMIN = SimpleNamespace(is_platform_admin=True, org_id=None)


def _budget_row(spent: str = "20.00", limit: str = "100.00") -> LLCAgentBudget:
    return LLCAgentBudget(
        company_id=str(uuid.uuid4()),
        agent_id="agent-x",
        budget_mode="dollars",
        budget_limit=Decimal(limit),
        budget_spent=Decimal(spent),
        tokens_spent=0,
        alert_threshold=0.8,
    )


def _session_returning(row: LLCAgentBudget) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    return MagicMock(execute=AsyncMock(return_value=result), commit=AsyncMock(), refresh=AsyncMock())


# ---------------------------------------------------------------------------
# GH#8493 — falsy-zero token metadata lookup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "counts, charged",
    [
        ({"prompt_tokens": 0, "input_tokens": 500, "completion_tokens": 7}, (0, 7)),
        ({"prompt_tokens": 100, "input_tokens": 999, "completion_tokens": 7}, (100, 7)),
        ({"input_tokens": 42, "output_tokens": 5}, (42, 5)),
        ({"prompt_tokens": 7, "completion_tokens": 0, "output_tokens": 300}, (7, 0)),
    ],
)
async def test_forwarded_cost_reads_a_zero_count_as_zero(monkeypatch, counts, charged) -> None:
    """GH#8493: a count of 0 must not fall through to the other provider's key."""
    service = MagicMock(ingest_cost_event=AsyncMock())
    monkeypatch.setattr("llc.services.accessors.get_budget_service", lambda: service)
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    adapter = AutoBotAgentAdapter({"agent_class": _FAKE_AGENT_PATH}, budget_session_factory=lambda: session)
    response = SimpleNamespace(metadata={**counts, "model": "m"})

    await adapter._forward_cost("run-1", response, {"agent_id": "a", "company_id": "c"})

    assert service.ingest_cost_event.await_args.args[3:5] == charged


# ---------------------------------------------------------------------------
# GH#8462 — update_limit passes budget_limit as Decimal not str
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_limit_uses_decimal_not_str(monkeypatch) -> None:
    """GH#8462: budget_limit must be sent as Decimal, not str, to the DB update."""
    session = _session_returning(_budget_row())
    service = MagicMock(audit_limit_update=AsyncMock())
    monkeypatch.setattr(budget_api, "_require_limit_admin", AsyncMock())
    monkeypatch.setattr(budget_api, "company_requires_budget_approval", AsyncMock(return_value=False))
    monkeypatch.setattr(budget_api.BudgetService, "invalidate_cache", AsyncMock())
    monkeypatch.setattr(budget_limit_update, "get_budget_service", lambda: service)
    body = budget_api.UpdateLimitRequest(budget_limit="150.50")

    await budget_api.update_limit("agent-x", body, Response(), session, {"id": str(uuid.uuid4())}, PLATFORM_ADMIN)

    statement = session.execute.await_args_list[-1].args[0]
    sent = statement.compile().params["budget_limit"]
    assert isinstance(sent, Decimal)
    assert sent == Decimal("150.50")


# ---------------------------------------------------------------------------
# GH#8461 — get_budget consolidated to 1 SELECT
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "spent, remaining, over, alert", [("20.00", "80.00", False, False), ("120", "-20", True, True)]
)
async def test_get_budget_single_select(spent, remaining, over, alert) -> None:
    """GH#8461: get_budget must compute derived values from one SELECT, not two."""
    session = _session_returning(_budget_row(spent=spent))

    answer = await budget_api.get_budget("agent-x", session, {}, PLATFORM_ADMIN)

    assert session.execute.await_count == 1
    assert (answer.remaining, answer.is_over_limit, answer.alert_triggered) == (Decimal(remaining), over, alert)


# ---------------------------------------------------------------------------
# GH#8478 — Sprint PATCH lifecycle guard (verified via AST — avoids full env import)
# ---------------------------------------------------------------------------


def test_lifecycle_guard_blocks_active_and_closed_in_source() -> None:
    """GH#8478: sprints.py locks the row, and its PATCH body refuses any status.

    ``test_patch_bodies_17694.py`` drives the refusal through the route.
    """
    import ast
    import os

    src_path = os.path.join(os.path.dirname(__file__), "..", "api", "sprints.py")
    with open(src_path, encoding="utf-8") as f:
        ast.parse(f.read())

    source = open(src_path, encoding="utf-8").read()
    assert "_status_is_not_patched" in source, "the sprint PATCH body no longer refuses a status"
    assert "with_for_update" in source, "SELECT FOR UPDATE missing from sprints.py"


# ---------------------------------------------------------------------------
# GH#8474 — LLCSprint model has new analytics columns (AST check)
# ---------------------------------------------------------------------------


def test_sprint_model_has_analytics_columns() -> None:
    """GH#8474: sprint.py model must declare velocity_actual, capacity_points, projection."""
    import os

    src_path = os.path.join(os.path.dirname(__file__), "..", "models", "sprint.py")
    with open(src_path, encoding="utf-8") as f:
        source = f.read()

    assert "velocity_actual" in source, "velocity_actual missing from LLCSprint model"
    assert "capacity_points" in source, "capacity_points missing from LLCSprint model"
    assert "projection" in source, "projection missing from LLCSprint model"


def test_sprint_migration_has_analytics_columns() -> None:
    """GH#8474: migration file must add all three analytics columns."""
    import glob
    import os

    mig_dir = os.path.join(os.path.dirname(__file__), "..", "..", "migrations", "versions")
    pattern = os.path.join(mig_dir, "*sprint_analytics*")
    files = glob.glob(pattern)
    assert files, "No sprint analytics migration file found"

    with open(files[0], encoding="utf-8") as f:
        source = f.read()
    assert "velocity_actual" in source
    assert "capacity_points" in source
    assert "projection" in source
