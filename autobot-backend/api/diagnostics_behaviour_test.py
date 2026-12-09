# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``/diagnostics/analyze-failure`` never sends the analysis engine's error text to the client (#22947).

The causal engine builds ``error_message`` from the caught exception; the route logs it and answers with a
fixed detail naming only the task the caller asked about.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import diagnostics as diagnostics_api
from testkit.behaviour_app_test import LEAK, behaviour_client, build_app

_ANALYZE = "/api/diagnostics/analyze-failure"


@pytest.fixture
def client(monkeypatch):
    failed = SimpleNamespace(analysis_status="failed", error_message=f"Analysis error: {LEAK}")
    engine = SimpleNamespace(analyze_failure=AsyncMock(return_value=failed))
    monkeypatch.setattr(diagnostics_api, "get_engine", lambda: engine)
    overrides = {diagnostics_api.get_current_user: lambda: {"username": "alice"}}
    return behaviour_client(build_app(diagnostics_api.router, "/api", overrides))


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.post(_ANALYZE, json={"task_id": "task-7"}),
        lambda c: c.get(_ANALYZE, params={"task_id": "task-7"}),
    ],
    ids=["post", "get"],
)
def test_a_failed_analysis_is_a_500_naming_the_task_without_the_engine_error(client, call) -> None:
    response = call(client)

    assert response.status_code == 500
    assert "task-7" in response.text
    assert LEAK not in response.text
