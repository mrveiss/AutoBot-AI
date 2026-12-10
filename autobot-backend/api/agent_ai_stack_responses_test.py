# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The ``api.agent`` research and development-analysis routes answer with the body their response model promises.

Pins #22953 (both routes omitted ``execution_time`` and analysis returned ``target_path=None`` against a ``str``
field, so every success was a 500), #22954 (the knowledge-base query read "Existingknowledge:") and #22955
(``handle_ai_stack_error`` returned the upstream AI Stack message and details to the client). The AI Stack client
and the knowledge base are test doubles; the user and config gates are overridden.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import agent as agent_api
from services.ai_stack_client import AIStackError
from utils.response_helpers import AI_STACK_ERROR_MESSAGE, handle_ai_stack_error

_BASE = "/api/agent"
_LEAK = "upstream-secret-sentinel"


@pytest.fixture
def ai(monkeypatch):
    ai = SimpleNamespace(
        multi_agent_query=AsyncMock(return_value={"summary": "s"}),
        analyze_development_speedup=AsyncMock(return_value={"issues_found": 0}),
    )
    monkeypatch.setattr(agent_api, "get_ai_stack_client", AsyncMock(return_value=ai))
    monkeypatch.setattr(agent_api, "scoped_reader", lambda _user: "reader")
    monkeypatch.setattr(agent_api, "filter_for_user_id", AsyncMock(side_effect=lambda results, _kb, _reader: results))
    return ai


@pytest.fixture
def client(ai):
    kb = SimpleNamespace(search=AsyncMock(return_value=[{"content": "a known fact"}]))
    app = FastAPI()
    app.include_router(agent_api.router, prefix=_BASE)
    app.dependency_overrides.update(
        {
            agent_api.get_current_user: lambda: {"username": "alice", "role": "admin"},
            agent_api.provide_knowledge_base: lambda: kb,
        }
    )
    return TestClient(app, raise_server_exceptions=False)


def test_a_comprehensive_research_success_carries_its_execution_time(client, ai) -> None:
    response = client.post(f"{_BASE}/research/comprehensive", json={"research_query": "q"})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["execution_time"] >= 0
    assert (data["agents_used"], data["result"]["summary"]) == (["research", "web_research_assistant"], "s")


def test_the_research_query_separates_the_existing_knowledge_label(client, ai) -> None:
    client.post(f"{_BASE}/research/comprehensive", json={"research_query": "q"})

    query = ai.multi_agent_query.await_args.kwargs["query"]
    assert query.startswith("q\n\nExisting knowledge:\n- a known fact")


def test_a_development_analysis_without_a_target_path_succeeds(client, ai) -> None:
    response = client.post(f"{_BASE}/development/analyze", json={})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["execution_time"] >= 0
    assert (data["target_path"], data["result"]["issues_found"]) == (None, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("upstream_status, status", [(None, 503), (500, 503), (404, 400)])
async def test_an_ai_stack_error_reaches_the_client_without_its_upstream_text(upstream_status, status) -> None:
    error = AIStackError(f"{_LEAK} message", upstream_status, {"trace": f"{_LEAK} details"})

    with pytest.raises(HTTPException) as raised:
        await handle_ai_stack_error(error, "Comprehensive research")

    assert raised.value.status_code == status
    assert raised.value.detail == {"error": AI_STACK_ERROR_MESSAGE, "context": "Comprehensive research"}


def test_a_failing_research_call_keeps_the_upstream_text_out_of_the_response(client, ai) -> None:
    ai.multi_agent_query.side_effect = AIStackError(f"{_LEAK} message", 500, {"trace": f"{_LEAK} details"})

    response = client.post(f"{_BASE}/research/comprehensive", json={"research_query": "q"})

    assert response.status_code == 503
    assert _LEAK not in response.text
