# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The price list is read before every other step of the background start (#24192)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from initialization import lifespan


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["update_app_state_multi", "_recover_agent_sessions"])
async def test_a_failing_start_step_does_not_keep_the_price_list_from_being_read(broken, monkeypatch):
    """The background start stops at the first step that raises, so what must not be lost stands before it."""
    started = AsyncMock()
    monkeypatch.setattr(lifespan, "start_pricing_cache_scheduler", started)
    monkeypatch.setattr(lifespan, "update_app_state_multi", AsyncMock())
    monkeypatch.setattr(lifespan, "_recover_agent_sessions", AsyncMock())
    failing = AsyncMock(side_effect=RuntimeError("step failed"))
    monkeypatch.setattr(lifespan, broken, failing)
    app = SimpleNamespace(state=SimpleNamespace())

    await lifespan.initialize_background_services(app)

    failing.assert_awaited()
    started.assert_awaited_once_with(app)
