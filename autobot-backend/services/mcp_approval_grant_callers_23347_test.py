# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: every ``redis_delete``, by any caller, needs the person-approved grant, from a parser-shaped call on."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api.redis_mcp.router import RedisToolCallRequest, call_redis_mcp_tool
from api.redis_mcp.tools import get_all_tools
from chat_workflow.tool_dispatch_guards import enforce_ai_line
from chat_workflow.tool_handler import ToolHandlerMixin, _try_mcp_dispatch
from services import mcp_approval_grant_23347_test as grant_tests
from services.ai_line_enforcement import Outcome, shown_call_fingerprint
from services.mcp_approval_grant import mint_grant
from services.mcp_dispatch import MCPDispatcher

# Fixtures of the sibling module, bound by assignment (an imported fixture name reads as redefined to flake8).
ledger = grant_tests.ledger  # autouse
bridge_client = grant_tests.bridge_client
router_module = grant_tests.router_module
SESSION = grant_tests.SESSION
_AsgiPoster = grant_tests._AsgiPoster
_http = grant_tests._http

ADMIN = {"user_id": "a1", "role": "admin", "auth_method": "jwt"}
PLAIN = {"user_id": "u1", "role": "user"}
CALLERS = pytest.mark.parametrize("caller", [ADMIN, PLAIN], ids=["admin", "non-admin"])
KEYS = {"keys": ["autobot:agent:x", "autobot:agent:y"]}


async def _delete(args, caller, http_request):
    handler = AsyncMock(return_value={"deleted": 2})
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}):
        request = RedisToolCallRequest(tool_name="redis_delete", arguments=args)
        return await call_redis_mcp_tool(request, caller, http_request), handler


def _grant_for(args, caller):
    return _http(mint_grant("redis_delete", args, user_id=caller["user_id"], session_id=SESSION))


@pytest.mark.asyncio
@CALLERS
async def test_a_delete_with_no_grant_is_refused(caller):
    out, handler = await _delete(KEYS, caller, _http())
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
@CALLERS
async def test_a_grant_for_exactly_those_keys_runs_the_delete_once(caller):
    http = _grant_for(KEYS, caller)
    first, handler = await _delete(KEYS, caller, http)
    replay, replay_handler = await _delete(KEYS, caller, http)
    assert first == {"deleted": 2}
    handler.assert_awaited_once_with(KEYS)
    assert replay["status"] == "approval_required"
    replay_handler.assert_not_awaited()


@pytest.mark.asyncio
@CALLERS
async def test_a_grant_for_other_keys_is_refused(caller):
    out, handler = await _delete(KEYS, caller, _grant_for({"keys": ["autobot:agent:x"]}, caller))
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_grant_does_not_lift_the_non_admin_namespace_limit_and_is_not_spent_by_the_refusal(ledger):
    outside = {"keys": ["session:victim"]}
    with pytest.raises(HTTPException) as refused:
        await _delete(outside, PLAIN, _grant_for(outside, PLAIN))
    assert refused.value.status_code == 403
    assert ledger.keys == {}


# -- the parser's call shape, through _try_mcp_dispatch, the dispatcher and the router --------------------------


def _parser_call():
    """The real parser's output for a model reply: the arguments are under ``params``."""
    reply = f"<TOOL_CALL name=\"redis_delete\" params='{json.dumps(KEYS)}'>cleanup</TOOL_CALL>"
    calls, _ = ToolHandlerMixin._extract_tool_calls_from_text(None, reply)  # the method reads no instance state
    assert calls[0]["params"] == KEYS and "arguments" not in calls[0]
    return calls[0]


def _dispatcher():
    schema = next(t.input_schema for t in get_all_tools() if t.name == "redis_delete")
    dispatcher = MCPDispatcher()
    dispatcher._cache_loaded = True
    dispatcher._ensure_cache_fresh = AsyncMock()
    dispatcher._would_deny = lambda tool_name, role: None  # RBAC has its own tests
    dispatcher._tool_cache = {
        "redis_delete": {"bridge": "redis_mcp", "endpoint": "/api/redis/mcp/redis_delete", "input_schema": schema}
    }
    return dispatcher


async def _run_parser_call(client, caller, person_said_yes):
    """The seam's two passes over one parser call: ``enforce_ai_line``, then ``_try_mcp_dispatch``."""
    call, results = _parser_call(), []
    handler = AsyncMock(return_value={"deleted": 2})
    approved = {shown_call_fingerprint(call["name"], call["params"])} if person_said_yes else set()
    ctx = SimpleNamespace(
        context={"verified_user_id": caller["user_id"]},
        session_id=SESSION,
        approved_fingerprints=frozenset(approved),
        consumed_grant=None,
        work_item_id=None,
    )
    isolated = MagicMock(get_or_create=AsyncMock(return_value=None))
    verdict = SimpleNamespace(outcome=Outcome.RUN)
    with (
        patch("services.ai_line_enforcement.enforce_line", AsyncMock(return_value=verdict)),
        patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=_dispatcher()),
        patch("services.mcp_dispatch.get_http_client", return_value=_AsgiPoster(client)),
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=isolated),
        patch("chat_workflow.tool_handler._run_before_tool_execute_hook", AsyncMock(return_value=None)),
        patch("chat_workflow.tool_permission_gate.VERIFIED_USER_KEY", "verified_user_id"),
        patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}),
    ):
        assert await enforce_ai_line(call, ctx, results) is None
        message = await _try_mcp_dispatch(
            "redis_delete", call, results, role=caller["role"], session_id=SESSION, ctx=ctx
        )
    return message, handler


@pytest.mark.asyncio
@CALLERS
async def test_an_approved_parser_shaped_delete_reaches_the_handler_with_its_keys(bridge_client, caller):
    message, handler = await _run_parser_call(bridge_client, caller, person_said_yes=True)
    assert message.type == "tool_result", message.content
    handler.assert_awaited_once_with(KEYS)


@pytest.mark.asyncio
@CALLERS
async def test_an_unapproved_parser_shaped_delete_is_refused_at_the_bridge(bridge_client, caller):
    message, handler = await _run_parser_call(bridge_client, caller, person_said_yes=False)
    assert message.metadata["approval_required"] is True
    handler.assert_not_awaited()


# -- the argument read serves every MCP tool, not only the delete ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shape, sent",
    [
        ({"params": {"key": "k"}}, {"key": "k"}),
        ({"arguments": {"key": "k"}}, {"key": "k"}),
        ({"params": {}, "arguments": {"key": "k"}}, {"key": "k"}),
        ({"params": {}}, {}),
        ({}, {}),
    ],
    ids=["params", "arguments", "empty-params", "no-args", "neither"],
)
async def test_the_dispatcher_receives_the_arguments_of_either_call_shape(shape, sent):
    dispatcher = MagicMock(ensure_loaded=AsyncMock(), find_tool=MagicMock(return_value={"input_schema": {}}))
    bridge_call = AsyncMock(return_value={"success": True, "result": "ok", "bridge": "redis_mcp"})
    stubs = {
        "enforce_ai_line": AsyncMock(return_value=None),
        "_run_before_tool_execute_hook": AsyncMock(return_value=None),
        "dispatch_bridge_call": bridge_call,
    }
    # The function's own globals: another test module loads a second tool_handler into sys.modules,
    # so a patch by dotted path can miss the function imported above.
    with (
        patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher),
        patch.dict(_try_mcp_dispatch.__globals__, stubs),
    ):
        await _try_mcp_dispatch("redis_get", {"name": "redis_get", **shape}, [])
    assert bridge_call.await_args.args[2] == sent
