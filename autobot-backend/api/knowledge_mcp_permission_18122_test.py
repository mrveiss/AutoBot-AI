# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge and manual MCP tool routes need the tool's declared permission over direct HTTP (#18122).

A read-only user could write through them: the routers checked sign-in only, and the permission was
enforced by the chat dispatcher alone.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth_rbac
from api import knowledge_mcp, manual_mcp
from auth_middleware import get_current_user
from services.run_jwt import run_jwt_principal

READ_ONLY = {"username": "r", "role": "readonly"}
UNBOUND_RUN = run_jwt_principal({"run_id": "r1"})


def _post(router, caller: dict, path: str, body: dict) -> int:
    """POST as *caller*, with no knowledge base: a 503 means the gate admitted the call."""
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: caller
    resolve = AsyncMock(return_value=caller)
    with (
        patch.object(auth_rbac, "get_current_user", resolve),
        patch.object(knowledge_mcp, "get_knowledge_base_async", AsyncMock(return_value=None)),
    ):
        return TestClient(app).post(path, json=body).status_code


@pytest.mark.parametrize(
    ("tool", "body"),
    [
        ("add_to_knowledge_base", {"content": "c"}),
        ("crawl_site", {"seed_urls": ["https://example.test"]}),
        ("redis_vector_operations", {"operation": "info"}),
    ],
)
def test_a_read_only_user_is_refused_a_tool_that_writes(tool: str, body: dict) -> None:
    assert _post(knowledge_mcp.router, READ_ONLY, f"/mcp/{tool}", body) == 403


def test_a_read_only_user_can_still_search() -> None:
    assert _post(knowledge_mcp.router, READ_ONLY, "/mcp/search_knowledge_base", {"query": "q"}) == 503


def test_the_dispatchers_user_bound_run_jwt_is_resolved_and_admitted() -> None:
    """The dispatcher's principal carries the chat user's role; the human-only resolver never sees it."""
    principal = run_jwt_principal({"run_id": "r1", "user_id": "u1", "user_role": "readonly"})
    with patch.object(auth_rbac, "resolve_human_user", AsyncMock(return_value=None)):
        assert _post(knowledge_mcp.router, principal, "/mcp/search_knowledge_base", {"query": "q"}) == 503


@pytest.mark.parametrize(
    ("router", "path", "body"),
    [
        (knowledge_mcp.router, "/mcp/search_knowledge_base", {"query": "q"}),
        (manual_mcp.router, "/mcp/lookup_man_page", {"command": "ls"}),
    ],
    ids=["knowledge", "manual"],
)
def test_a_caller_with_no_grant_is_refused(router, path: str, body: dict) -> None:
    assert _post(router, UNBOUND_RUN, path, body) == 403
