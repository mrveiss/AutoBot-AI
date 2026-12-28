# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every caller of the source registry handles `RegistryUnavailable` on purpose (#17982).

`get_source` used to return None when the registry
could not be read, which each caller read as "no such source". They raise now, so
each caller either fails loudly with a clear status or degrades deliberately.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.codebase_analytics.endpoints.shared import authorize_source_access
from api.codebase_analytics.source_storage import RegistryUnavailable

_DOWN = AsyncMock(side_effect=RegistryUnavailable("down"))


@pytest.mark.asyncio
async def test_authorization_answers_503_for_a_fault_and_404_for_an_unknown_id():
    with patch("api.codebase_analytics.source_storage.get_source", _DOWN):
        with pytest.raises(HTTPException) as fault:
            await authorize_source_access("some-id", {"username": "u"})
    with patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=None)):
        with pytest.raises(HTTPException) as unknown:
            await authorize_source_access("some-id", {"username": "u"})
    assert fault.value.status_code == 503 and unknown.value.status_code == 404


def test_the_app_level_handler_turns_an_unhandled_fault_into_503():
    from initialization.registry_handlers import register_registry_handlers

    app = FastAPI()
    register_registry_handlers(app)

    @app.get("/boom")
    async def boom():
        raise RegistryUnavailable("secret-host:6379 refused")

    response = TestClient(app).get("/boom")
    assert response.status_code == 503
    assert "secret-host" not in response.text, "the cause is logged, never returned"


@pytest.mark.asyncio
async def test_the_project_list_degrades_without_the_source_summary():
    from llc.api.sprints import _project_source_summary

    with patch("api.codebase_analytics.source_storage.get_source", _DOWN):
        assert await _project_source_summary("11111111-1111-1111-1111-111111111111") is None


@pytest.mark.asyncio
async def test_a_registry_outage_keeps_the_owed_source_removal():
    """A fault is not "no such source": the outbox entry is kept and retried, never cleared (#22642)."""
    from llc.services.code_source_removal import drain_source_removals

    entry = SimpleNamespace(id="e1", code_source_id="some-id", attempts=0, stuck_at=None)
    result = MagicMock()
    result.scalars.return_value.all.return_value = [entry]
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    session.scalar = AsyncMock(return_value=0)
    with patch("api.codebase_analytics.source_storage.get_source", _DOWN):
        counts = await drain_source_removals(session)
    session.delete.assert_not_awaited()
    assert counts["failed"] == 1 and entry.last_error == "RegistryUnavailable"
