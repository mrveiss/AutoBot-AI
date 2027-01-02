# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The model optimiser check runs, and leaves the ranking data alone (#24407)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import utils.model_optimizer as model_optimizer
from utils.system_validator import SystemValidator


@pytest.mark.asyncio
async def test_the_check_reaches_every_step_and_records_no_measurement(monkeypatch) -> None:
    optimizer = SimpleNamespace(
        refresh_available_models=AsyncMock(return_value=[SimpleNamespace(name="a"), SimpleNamespace(name="b")]),
        analyze_task_complexity=lambda request: model_optimizer.ModelCapabilityTier.SIMPLE,
        select_optimal_model=AsyncMock(return_value="a"),
        track_model_performance=AsyncMock(),
        get_optimization_suggestions=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(model_optimizer, "get_model_optimizer", lambda: optimizer)

    results = await SystemValidator().validate_model_optimization()

    names = [result.test_name for result in results]
    assert "System Error" not in names
    assert {"Complexity Analysis", "Model Selection", "Optimization Suggestions"} <= set(names)
    optimizer.track_model_performance.assert_not_awaited()
