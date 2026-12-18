# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: a bridge's approval gate accepts only the server-stamped grant for this exact call."""

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.redis_mcp.router import RedisToolCallRequest, call_redis_mcp_tool
from chat_workflow.mcp_approval_message import build_mcp_approval_message
from chat_workflow.tool_dispatch_guards import COMMAND_APPROVED_KEY, NOT_RUN_NEEDS_APPROVAL
from chat_workflow.tool_permission_gate import caller_identity
from services.mcp_approval_grant import GRANT_HEADER, GRANT_TTL_SECONDS, grant_is_valid, mint_grant
from services.mcp_dispatch import MCPDispatcher

router_module = importlib.import_module("api.redis_mcp.router")
ADMIN = {"user_id": "a1", "role": "admin"}
ARGS = {"key": "autobot:agent:x"}


def _http(token=None):
    headers = {GRANT_HEADER: token} if token else {}
    return SimpleNamespace(headers=headers)


async def _delete(args, http_request=None):
    handler = AsyncMock(return_value={"deleted": 1})
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}):
        out = await call_redis_mcp_tool(
            RedisToolCallRequest(tool_name="redis_delete", arguments=args), ADMIN, http_request
        )
    return out, handler


# -- the grant itself ------------------------------------------------------------------------------------------


def test_a_minted_grant_is_valid_for_its_exact_call():
    assert grant_is_valid(mint_grant("redis_delete", ARGS), "redis_delete", ARGS)


@pytest.mark.parametrize("bad", [None, "", "x", "1.2.3", "abc.def", 5])
def test_a_missing_or_malformed_grant_is_not_a_grant(bad):
    assert not grant_is_valid(bad, "redis_delete", ARGS)


def test_a_grant_for_another_call_or_tool_is_refused():
    token = mint_grant("redis_delete", ARGS)
    assert not grant_is_valid(token, "redis_delete", {"key": "autobot:agent:other"})
    assert not grant_is_valid(token, "redis_flush", ARGS)


def test_an_expired_grant_is_refused_and_a_fresh_one_is_not():
    token = mint_grant("redis_delete", ARGS, now=1000)
    assert not grant_is_valid(token, "redis_delete", ARGS, now=1000 + GRANT_TTL_SECONDS + 1)
    assert grant_is_valid(token, "redis_delete", ARGS, now=1000 + GRANT_TTL_SECONDS - 1)


def test_a_forged_mac_is_refused():
    stamp = mint_grant("redis_delete", ARGS).split(".")[0]
    assert not grant_is_valid(f"{stamp}.{'0' * 64}", "redis_delete", ARGS)


# -- the bridge gate -------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{**ARGS, "approved": True}, {**ARGS, "approved": "true"}, {**ARGS, "approved": 1}])
async def test_a_model_supplied_approved_flag_alone_is_refused(args):
    out, handler = await _delete(args, _http())
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_http_request_and_no_flag_is_refused():
    out, handler = await _delete(ARGS, None)
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_call_with_the_server_grant_runs_once():
    args = {**ARGS, "approved": True}  # contrast: the flag is ignored, the grant is what counts
    out, handler = await _delete(args, _http(mint_grant("redis_delete", args)))
    assert out == {"deleted": 1}
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_grant_for_a_different_call_does_not_open_the_gate():
    out, handler = await _delete(ARGS, _http(mint_grant("redis_delete", {"key": "autobot:agent:other"})))
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_tool_that_needs_no_approval_is_unaffected_by_the_grant():
    handler = AsyncMock(return_value={"v": 1})
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_get": handler}):
        out = await call_redis_mcp_tool(RedisToolCallRequest(tool_name="redis_get", arguments=ARGS), ADMIN, _http())
    assert out == {"v": 1}


# -- the dispatcher stamps it only for a person-approved call ----------------------------------------------------


def _post_capturing(captured):
    response = MagicMock(status=200)
    response.json = AsyncMock(return_value={"ok": True})
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=False)

    async def post(url, **kwargs):
        captured.update(kwargs)
        return ctx

    return SimpleNamespace(post=post)


async def _bridge_call(person_approved):
    captured = {}
    isolated = MagicMock(get_or_create=AsyncMock(return_value=None))
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=_post_capturing(captured)),
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=isolated),
    ):
        await MCPDispatcher()._call_bridge(
            "redis_delete", "redis_mcp", "/api/redis/mcp/redis_delete", ARGS, person_approved=person_approved
        )
    return captured


@pytest.mark.asyncio
async def test_the_dispatcher_stamps_the_grant_for_a_person_approved_call():
    sent = await _bridge_call(True)
    assert grant_is_valid(sent["headers"][GRANT_HEADER], "redis_delete", ARGS)


@pytest.mark.asyncio
async def test_the_dispatcher_stamps_nothing_for_a_call_nobody_approved():
    assert "headers" not in await _bridge_call(False)


# -- only the AI-line seam's marker becomes person_approved --------------------------------------------------------


def test_only_the_seams_marker_makes_a_call_person_approved():
    ctx = SimpleNamespace(context={})
    assert caller_identity(ctx, "s", {"name": "redis_delete", COMMAND_APPROVED_KEY: True})["person_approved"] is True
    # contrast: the model's own `approved` argument, a truthy non-marker, and no call at all
    assert (
        caller_identity(ctx, "s", {"name": "redis_delete", "arguments": {"approved": True}})["person_approved"] is False
    )
    assert caller_identity(ctx, "s", {COMMAND_APPROVED_KEY: "yes"})["person_approved"] is False
    assert caller_identity(ctx, "s")["person_approved"] is False


# -- the hold result tells the model nothing about a flag -----------------------------------------------------------


def test_the_hold_message_says_not_run_needs_approval_and_names_no_flag():
    message = build_mcp_approval_message("redis_delete", "redis_mcp", {"message": "needs a person's approval."}, [])
    assert NOT_RUN_NEEDS_APPROVAL in message.content
    assert "approved" not in message.content.lower().replace("approval", "")
    assert message.metadata["approval_required"] is True


# -- one yes, one grant: the seam marks the call a person approved, once ---------------------------------------------


def _seam_ctx(call):
    from services.ai_line_enforcement import shown_call_fingerprint

    fingerprint = shown_call_fingerprint(call["name"], call["arguments"])
    return SimpleNamespace(
        context={},
        session_id="s",
        approved_fingerprints=frozenset({fingerprint}),
        consumed_grant=None,
        work_item_id=None,
    )


async def _enforce(call, ctx):
    from chat_workflow.tool_dispatch_guards import enforce_ai_line
    from services.ai_line_enforcement import Outcome

    verdict = SimpleNamespace(outcome=Outcome.RUN)
    dispatcher = SimpleNamespace(has_tool=AsyncMock(return_value=True))
    with (
        patch("services.ai_line_enforcement.enforce_line", AsyncMock(return_value=verdict)),
        patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=dispatcher),
    ):
        return await enforce_ai_line(call, ctx, [])


@pytest.mark.asyncio
async def test_the_call_a_person_approved_is_marked_on_its_second_pass_and_only_once():
    first = {"name": "redis_delete", "arguments": dict(ARGS)}
    ctx = _seam_ctx(first)
    assert await _enforce(first, ctx) is None  # the seam spends the person's yes and grants the second pass
    second = {**first, "name": "redis_delete"}
    assert await _enforce(second, ctx) is None
    assert caller_identity(ctx, "s", second)["person_approved"] is True
    repeat = {"name": "redis_delete", "arguments": dict(ARGS)}  # contrast: the same call again has no yes left
    assert await _enforce(repeat, ctx) is None  # (the patched line says RUN) ...
    assert caller_identity(ctx, "s", repeat)["person_approved"] is False  # ... but no grant is stamped for it


@pytest.mark.asyncio
async def test_a_model_supplied_marker_is_dropped_by_the_seam():
    call = {"name": "redis_delete", "arguments": dict(ARGS), COMMAND_APPROVED_KEY: True}
    ctx = SimpleNamespace(context={}, session_id="s", approved_fingerprints=frozenset(), consumed_grant=None)
    await _enforce(call, ctx)
    assert caller_identity(ctx, "s", call)["person_approved"] is False
