# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the LLC chat-agent tools (#11501 T1).

dispatch_llc_tool routes create_task/update_goal/request_approval/
record_decision to the existing llc/services, company-scoped, opening its own
DB session. These tests mock the session factory + services so no DB is needed.
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc import agent_tools
from llc.agent_tools import LLC_TOOL_NAMES, LLC_TOOL_SCHEMAS, LLCToolError, dispatch_llc_tool

_COMPANY = str(uuid.uuid4())
_USER = str(uuid.uuid4())


def _patch_session():
    """Patch _session_factory so `async with factory()() as s: async with s.begin()` works."""
    session = MagicMock()

    @asynccontextmanager
    async def _begin():
        yield

    session.begin = _begin

    @asynccontextmanager
    async def _sess_cm():
        yield session

    factory = MagicMock(return_value=_sess_cm())
    return patch.object(agent_tools, "_session_factory", return_value=factory), session


# ---------------------------------------------------------------------------
# schema surface
# ---------------------------------------------------------------------------


def test_four_tools_registered():
    assert LLC_TOOL_NAMES == {"create_task", "update_goal", "request_approval", "record_decision"}
    for schema in LLC_TOOL_SCHEMAS.values():
        assert schema["type"] == "object" and "properties" in schema


def test_module_schemas_are_validated_like_builtins():
    # #11501: LLC schemas must be validated like any built-in tool. Importing
    # chat_workflow pulls the full chat pipeline (heavy); skip where that chain
    # isn't importable in this env — it runs in CI where deps are present.
    try:
        from chat_workflow.tool_handler import _validate_builtin_tool_arguments
    except Exception as exc:  # noqa: BLE001 — env-dependent import chain
        pytest.skip(f"chat_workflow not importable here: {exc}")
    for name, schema in LLC_TOOL_SCHEMAS.items():
        if schema.get("required"):
            assert _validate_builtin_tool_arguments(name, {"params": {}}) is not None


# ---------------------------------------------------------------------------
# company-context guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_company_id_raises():
    with pytest.raises(LLCToolError):
        await dispatch_llc_tool("create_task", {"title": "x"}, None)


@pytest.mark.asyncio
async def test_unknown_tool_raises():
    with pytest.raises(LLCToolError):
        await dispatch_llc_tool("nope", {}, _COMPANY)


# ---------------------------------------------------------------------------
# dispatch → service
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_task_calls_work_item_service_with_authed_actor():
    p, session = _patch_session()
    item = MagicMock(id=uuid.uuid4())
    svc = MagicMock()
    svc.create = AsyncMock(return_value=item)
    with p, patch("llc.services.accessors.get_work_item_service", return_value=svc):
        out = await dispatch_llc_tool("create_task", {"title": "Write Q3 report", "priority": "high"}, _COMPANY, _USER)
    assert out["status"] == "success" and out["entity_type"] == "work_item"
    assert svc.create.await_args.kwargs["company_id"] == _COMPANY
    assert svc.create.await_args.kwargs["title"] == "Write Q3 report"
    # #11501 review: audit actor = authenticated user, not LLM params.
    assert svc.create.await_args.kwargs["created_by_user_id"] == _USER


@pytest.mark.asyncio
async def test_create_task_malformed_hierarchy_id_is_tool_error():
    """A malformed project_id/parent_id (UUID parse ValueError) is a structured tool error."""
    p, _ = _patch_session()
    svc = MagicMock()
    svc.create = AsyncMock(side_effect=ValueError("badly formed hexadecimal UUID string"))
    with p, patch("llc.services.work_item_service.WorkItemService", return_value=svc):
        with pytest.raises(LLCToolError, match="invalid project_id or parent_id"):
            await dispatch_llc_tool("create_task", {"title": "T", "parent_id": "not-a-uuid"}, _COMPANY, _USER)


@pytest.mark.asyncio
async def test_create_task_blank_title_is_tool_error():
    p, _ = _patch_session()
    with p:
        with pytest.raises(LLCToolError):
            await dispatch_llc_tool("create_task", {"title": "   "}, _COMPANY, _USER)


@pytest.mark.asyncio
async def test_request_approval_uses_authed_user_not_params():
    p, _ = _patch_session()
    appr = MagicMock(id=uuid.uuid4())
    svc = MagicMock()
    svc.request_approval = AsyncMock(return_value=appr)
    forged = str(uuid.uuid4())
    with p, patch("llc.services.approval.ApprovalService", return_value=svc):
        out = await dispatch_llc_tool(
            # LLM tries to forge requested_by — must be IGNORED (#11501 review).
            "request_approval",
            {"summary": "Approve the new hire", "requested_by": forged},
            _COMPANY,
            _USER,
        )
    assert out["status"] == "success" and out["entity_type"] == "approval"
    assert svc.request_approval.await_args.kwargs["company_id"] == uuid.UUID(_COMPANY)
    assert svc.request_approval.await_args.kwargs["requested_by"] == uuid.UUID(_USER)


@pytest.mark.asyncio
async def test_request_approval_without_authed_user_is_error():
    p, _ = _patch_session()
    with p:
        with pytest.raises(LLCToolError):
            await dispatch_llc_tool("request_approval", {"summary": "x"}, _COMPANY, None)


@pytest.mark.asyncio
async def test_update_goal_rejects_cross_tenant():
    """#11501 review (IDOR): a goal owned by another company must not be updated."""
    p, _ = _patch_session()
    other_company_goal = MagicMock(company_id=str(uuid.uuid4()))
    svc = MagicMock()
    svc.get = AsyncMock(return_value=other_company_goal)
    svc.update = AsyncMock()
    with p, patch("llc.services.goal.GoalService", return_value=svc):
        with pytest.raises(LLCToolError):
            await dispatch_llc_tool("update_goal", {"goal_id": str(uuid.uuid4()), "status": "done"}, _COMPANY, _USER)
    svc.update.assert_not_awaited()  # never mutated the foreign goal


@pytest.mark.asyncio
async def test_update_goal_same_tenant_updates():
    p, _ = _patch_session()
    gid = uuid.uuid4()
    goal = MagicMock(company_id=_COMPANY)
    svc = MagicMock()
    svc.get = AsyncMock(return_value=goal)
    svc.update = AsyncMock(return_value=goal)
    with p, patch("llc.services.goal.GoalService", return_value=svc):
        out = await dispatch_llc_tool("update_goal", {"goal_id": str(gid), "status": "done"}, _COMPANY, _USER)
    assert out["status"] == "success" and out["entity_type"] == "goal"
    assert svc.update.await_args.kwargs["goal_id"] == gid


@pytest.mark.asyncio
async def test_update_goal_not_found_is_error():
    p, _ = _patch_session()
    svc = MagicMock()
    svc.get = AsyncMock(return_value=None)
    with p, patch("llc.services.goal.GoalService", return_value=svc):
        with pytest.raises(LLCToolError):
            await dispatch_llc_tool("update_goal", {"goal_id": str(uuid.uuid4())}, _COMPANY, _USER)


@pytest.mark.asyncio
async def test_record_decision_needs_no_service():
    p, _ = _patch_session()
    with p:
        out = await dispatch_llc_tool("record_decision", {"decision": "Ship v2 on Friday"}, _COMPANY, _USER)
    assert out["status"] == "success" and out["entity_type"] == "decision"
    assert out["decision"] == "Ship v2 on Friday"
