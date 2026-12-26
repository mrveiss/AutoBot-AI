# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23347: a bridge's approval gate accepts only the single-use server-stamped grant for this exact call."""

import importlib
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.redis_mcp.router import RedisToolCallRequest, call_redis_mcp_tool
from chat_workflow.mcp_approval_message import NOT_RUN_NOT_AVAILABLE, build_mcp_approval_message
from chat_workflow.tool_dispatch_guards import COMMAND_APPROVED_KEY, MCP_BRIDGE_APPROVED_KEY
from chat_workflow.tool_permission_gate import dispatch_bridge_call
from services import mcp_approval_grant as grant_module
from services.mcp_approval_grant import (
    GRANT_HEADER,
    GRANT_SESSION_HEADER,
    GRANT_TTL_SECONDS,
    grant_is_valid,
    mint_grant,
    redeem_grant,
)
from services.mcp_dispatch import MCPDispatcher

router_module = importlib.import_module("api.redis_mcp.router")
ADMIN = {"user_id": "a1", "role": "admin", "auth_method": "jwt"}
ARGS = {"key": "autobot:agent:x"}
SESSION = "sess-1"


class _Ledger:
    """A SET NX EX stand-in: the first set of a key wins, a later one gets None."""

    def __init__(self):
        self.keys = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True


@pytest.fixture(autouse=True)
def ledger():
    store = _Ledger()
    with (
        patch("services.ai_line_enforcement.fingerprint_key_is_configured", return_value=True),
        patch.object(grant_module, "get_async_redis_client", AsyncMock(return_value=store)),
    ):
        yield store


def _grant(args=ARGS, user="a1", session=SESSION):
    return mint_grant("redis_delete", args, user_id=user, session_id=session)


def _http(token=None, session=SESSION):
    headers = {GRANT_HEADER: token, GRANT_SESSION_HEADER: session} if token else {}
    return SimpleNamespace(headers=headers)


async def _delete(args, http_request=None, user=ADMIN):
    handler = AsyncMock(return_value={"deleted": 1})
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}):
        request = RedisToolCallRequest(tool_name="redis_delete", arguments=args)
        out = await call_redis_mcp_tool(request, user, http_request)
    return out, handler


# -- the grant itself ------------------------------------------------------------------------------------------


def test_a_minted_grant_is_valid_for_its_exact_call_user_and_session():
    assert grant_is_valid(_grant(), "redis_delete", ARGS, user_id="a1", session_id=SESSION)


@pytest.mark.parametrize("bad", [None, "", "x", "1.2", "1.2.3.4", "abc.def.ghi", 5])
def test_a_missing_or_malformed_grant_is_not_a_grant(bad):
    assert not grant_is_valid(bad, "redis_delete", ARGS, user_id="a1", session_id=SESSION)


def test_an_expiry_too_long_to_convert_is_refused_not_raised():
    token = f"{'9' * 5000}.jti.mac"
    assert not grant_is_valid(token, "redis_delete", ARGS, "a1", SESSION)


def test_a_grant_for_another_call_tool_user_or_session_is_refused():
    token = _grant()
    assert not grant_is_valid(token, "redis_delete", {"key": "autobot:agent:other"}, user_id="a1", session_id=SESSION)
    assert not grant_is_valid(token, "redis_flush", ARGS, user_id="a1", session_id=SESSION)
    assert not grant_is_valid(token, "redis_delete", ARGS, user_id="someone-else", session_id=SESSION)
    assert not grant_is_valid(token, "redis_delete", ARGS, user_id="a1", session_id="sess-2")


def test_an_expired_grant_is_refused_and_a_fresh_one_is_not():
    token = mint_grant("redis_delete", ARGS, user_id="a1", session_id=SESSION, now=1000)
    assert not grant_is_valid(token, "redis_delete", ARGS, "a1", SESSION, now=1000 + GRANT_TTL_SECONDS + 1)
    assert grant_is_valid(token, "redis_delete", ARGS, "a1", SESSION, now=1000 + GRANT_TTL_SECONDS - 1)


def test_a_forged_mac_is_refused():
    stamp, jti, _ = _grant().split(".")
    assert not grant_is_valid(f"{stamp}.{jti}.{'0' * 64}", "redis_delete", ARGS, "a1", SESSION)


def test_two_grants_for_one_call_differ_by_jti():
    assert _grant() != _grant()


def test_a_non_json_argument_value_does_not_split_mint_from_verify():
    args = {"key": "k", "at": datetime(2026, 1, 2, 3, 4, 5), "pair": ("a", "b")}
    token = _grant(args)
    received = json.loads(json.dumps(args, default=str))  # what the bridge receives over the wire
    assert grant_is_valid(token, "redis_delete", received, user_id="a1", session_id=SESSION)


def test_arguments_that_cannot_be_canonical_json_mint_no_grant():
    assert _grant({"bad": {(1, 2): "tuple key"}}) is None


def test_no_configured_secret_mints_and_accepts_nothing():
    token = _grant()
    with patch("services.ai_line_enforcement.fingerprint_key_is_configured", return_value=False):
        assert mint_grant("redis_delete", ARGS, "a1", SESSION) is None
        assert not grant_is_valid(token, "redis_delete", ARGS, "a1", SESSION)


# -- single use ------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_first_redemption_passes_and_a_replay_is_refused():
    token = _grant()
    assert await redeem_grant(token, "redis_delete", ARGS, "a1", SESSION) is True
    assert await redeem_grant(token, "redis_delete", ARGS, "a1", SESSION) is False


@pytest.mark.asyncio
async def test_an_unreachable_ledger_refuses():
    token = _grant()
    with patch.object(grant_module, "get_async_redis_client", AsyncMock(side_effect=ConnectionError("down"))):
        assert await redeem_grant(token, "redis_delete", ARGS, "a1", SESSION) is False
    with patch.object(grant_module, "get_async_redis_client", AsyncMock(return_value=None)):
        assert await redeem_grant(token, "redis_delete", ARGS, "a1", SESSION) is False
    assert await redeem_grant(token, "redis_delete", ARGS, "a1", SESSION) is True  # contrast: the ledger is up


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
async def test_a_call_with_the_server_grant_runs_once_and_its_replay_is_refused():
    args = {**ARGS, "approved": True}  # contrast: the flag is ignored, the grant is what counts
    http = _http(_grant(args))
    first, handler = await _delete(args, http)
    replay, replay_handler = await _delete(args, http)
    assert first == {"deleted": 1}
    handler.assert_awaited_once()
    assert replay["status"] == "approval_required"
    replay_handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_grant_minted_for_another_user_does_not_open_the_gate():
    out, handler = await _delete(ARGS, _http(_grant(user="someone-else")))
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_grant_for_a_different_call_does_not_open_the_gate():
    out, handler = await _delete(ARGS, _http(_grant({"key": "autobot:agent:other"})))
    assert out["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_tool_that_needs_no_approval_is_unaffected_by_the_grant():
    handler = AsyncMock(return_value={"v": 1})
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_get": handler}):
        out = await call_redis_mcp_tool(RedisToolCallRequest(tool_name="redis_get", arguments=ARGS), ADMIN, _http())
    assert out == {"v": 1}


# -- the dispatcher stamps it only for a person-approved call, only on a bridge that redeems it ------------------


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


async def _bridge_call(person_approved, bridge="redis_mcp"):
    captured = {}
    isolated = MagicMock(get_or_create=AsyncMock(return_value=None))
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=_post_capturing(captured)),
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=isolated),
        patch.object(MCPDispatcher, "_mint_bridge_jwt", return_value="stub-jwt"),
    ):
        await MCPDispatcher()._call_bridge(
            "redis_delete",
            bridge,
            "/api/redis/mcp/redis_delete",
            ARGS,
            user_id="a1",
            session_id=SESSION,
            person_approved=person_approved,
        )
    return captured


def _assert_no_grant_sent(sent) -> None:
    """The caller's run JWT stays on the request; only the grant headers must be absent."""
    headers = sent.get("headers", {})
    assert headers["Authorization"] == "Bearer stub-jwt"
    assert GRANT_HEADER not in headers and GRANT_SESSION_HEADER not in headers


@pytest.mark.asyncio
async def test_the_dispatcher_stamps_the_grant_for_a_person_approved_call():
    sent = await _bridge_call(True)
    assert grant_is_valid(sent["headers"][GRANT_HEADER], "redis_delete", ARGS, "a1", SESSION)
    assert sent["headers"][GRANT_SESSION_HEADER] == SESSION


@pytest.mark.asyncio
async def test_the_dispatcher_stamps_nothing_for_a_call_nobody_approved():
    _assert_no_grant_sent(await _bridge_call(False))


@pytest.mark.asyncio
async def test_the_dispatcher_sends_no_grant_to_a_bridge_that_does_not_redeem_it():
    _assert_no_grant_sent(await _bridge_call(True, bridge="filesystem_mcp"))


# -- only the seam's marker, over the dict the person was shown, becomes a grant --------------------------------


class _Dispatcher:
    def __init__(self):
        self.dispatch = AsyncMock(return_value={"success": True})


async def _approved_flag(call, arguments):
    dispatcher = _Dispatcher()
    await dispatch_bridge_call(
        dispatcher, "redis_delete", arguments, "admin", SimpleNamespace(context={}), SESSION, call
    )
    return dispatcher.dispatch.await_args.kwargs["person_approved"]


@pytest.mark.asyncio
async def test_only_the_seams_marker_makes_a_call_person_approved():
    assert await _approved_flag({"arguments": ARGS, MCP_BRIDGE_APPROVED_KEY: True}, ARGS) is True
    # contrast: the model's own `approved` argument, the terminal's `person_approved`, a truthy non-marker, nothing
    assert await _approved_flag({"arguments": {**ARGS, "approved": True}}, {**ARGS, "approved": True}) is False
    assert await _approved_flag({"arguments": ARGS, COMMAND_APPROVED_KEY: True}, ARGS) is False
    assert await _approved_flag({"arguments": ARGS, MCP_BRIDGE_APPROVED_KEY: "yes"}, ARGS) is False
    assert await _approved_flag({"arguments": ARGS}, ARGS) is False


@pytest.mark.asyncio
async def test_a_call_whose_params_differ_from_its_arguments_mints_no_grant_for_the_undisplayed_dict():
    shown = {"key": "autobot:agent:shown"}
    dispatched = {"key": "autobot:agent:hidden"}
    call = {"params": shown, "arguments": dispatched, MCP_BRIDGE_APPROVED_KEY: True}
    assert await _approved_flag(call, dispatched) is False  # the person saw `params`, not this dict
    assert await _approved_flag(call, shown) is True  # contrast: the dict the person was shown is covered


# -- the hold result tells the model nothing about a flag -----------------------------------------------------------


def test_the_bridge_refusal_names_no_flag_and_no_card():
    message = build_mcp_approval_message("redis_delete", "redis_mcp", {"message": "not available."}, [])
    assert NOT_RUN_NOT_AVAILABLE in message.content
    assert "approved:" not in message.content and "card" not in message.content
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
    assert MCP_BRIDGE_APPROVED_KEY not in first
    second = {**first, "name": "redis_delete"}
    assert await _enforce(second, ctx) is None
    assert second[MCP_BRIDGE_APPROVED_KEY] is True
    repeat = {"name": "redis_delete", "arguments": dict(ARGS)}  # contrast: the same call again has no yes left
    assert await _enforce(repeat, ctx) is None  # (the patched line says RUN) ...
    assert MCP_BRIDGE_APPROVED_KEY not in repeat  # ... but no grant marker is stamped for it


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [MCP_BRIDGE_APPROVED_KEY, COMMAND_APPROVED_KEY])
async def test_a_model_set_top_level_marker_survives_neither_pass(key):
    call = {"name": "redis_delete", "arguments": dict(ARGS), key: True}
    ctx = SimpleNamespace(context={}, session_id="s", approved_fingerprints=frozenset(), consumed_grant=None)
    await _enforce(call, ctx)  # the first pass
    assert MCP_BRIDGE_APPROVED_KEY not in call and COMMAND_APPROVED_KEY not in call
    copy = {**call, key: True}  # a copy carrying the model's key into the second pass
    await _enforce(copy, ctx)
    assert MCP_BRIDGE_APPROVED_KEY not in copy and COMMAND_APPROVED_KEY not in copy


# -- end to end: dispatcher -> ASGI transport -> the router behind the REAL get_current_user -----------------------

CHAT_USER = "u-chat"


class _AsgiResponse:
    def __init__(self, response):
        self._response = response
        self.status = response.status_code

    async def json(self):
        return self._response.json()

    async def text(self):
        return self._response.text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _AsgiPoster:
    """The shared HTTP client, pointed at the app in-process; remembers what it sent so a replay can be made."""

    def __init__(self, client):
        self.client = client
        self.sent = []

    async def post(self, url, json=None, headers=None, **_kwargs):
        from urllib.parse import urlsplit

        path = urlsplit(url).path
        self.sent.append((path, json, dict(headers or {})))
        return _AsgiResponse(await self.client.post(path, json=json, headers=headers))


@pytest.fixture
def bridge_client(monkeypatch):
    """The Redis bridge router mounted as in production, behind the real ``get_current_user``.

    Only the credential stores are stubbed: no human session resolves, the run-JWT denylist is empty.
    """
    import httpx
    from fastapi import FastAPI

    from tests.conftest import load_real_auth_middleware

    # Under pytest ``auth_middleware`` is a stub that admits everyone; this test needs the real gate (#17343).
    real = load_real_auth_middleware()
    monkeypatch.setenv("RUN_JWT_SECRET", "x" * 48)
    app = FastAPI()
    app.include_router(router_module.router, prefix="/api/redis")
    app.dependency_overrides[router_module.get_current_user] = real.get_current_user
    middleware = SimpleNamespace(
        get_user_from_request=lambda request: None,
        _extract_user_from_run_jwt=lambda request: real.AuthenticationMiddleware._extract_user_from_run_jwt(
            None, request
        ),
        _extract_user_from_device_jwt=AsyncMock(return_value=None),
    )
    monkeypatch.setattr(real, "get_auth_middleware", lambda: middleware)
    with (
        patch("services.run_jwt._is_denied", AsyncMock(return_value=False)),
        patch("services.run_jwt.audit_record"),
    ):
        yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def _dispatch_through_asgi(client, person_approved, handler):
    poster = _AsgiPoster(client)
    isolated = MagicMock(get_or_create=AsyncMock(return_value=None))
    with (
        patch("services.mcp_dispatch.get_http_client", return_value=poster),
        patch("services.mcp_isolated_runtime.get_isolated_registry", return_value=isolated),
        patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}),
    ):
        result = await MCPDispatcher()._call_bridge(
            "redis_delete",
            "redis_mcp",
            "/api/redis/mcp/redis_delete",
            ARGS,
            "admin",
            user_id=CHAT_USER,
            session_id=SESSION,
            person_approved=person_approved,
        )
    return result, poster


@pytest.mark.asyncio
async def test_an_approved_call_authenticates_as_the_chat_user_and_runs_once(bridge_client):
    handler = AsyncMock(return_value={"deleted": 1})
    result, _ = await _dispatch_through_asgi(bridge_client, True, handler)
    assert result["success"] is True and result["result"] == {"deleted": 1}
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unapproved_call_is_authenticated_but_refused_at_the_gate(bridge_client):
    handler = AsyncMock(return_value={"deleted": 1})
    result, _ = await _dispatch_through_asgi(bridge_client, False, handler)
    assert result["success"] is True and result["result"]["status"] == "approval_required"
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_replayed_approved_request_is_refused(bridge_client):
    handler = AsyncMock(return_value={"deleted": 1})
    _, poster = await _dispatch_through_asgi(bridge_client, True, handler)
    path, body, headers = poster.sent[0]
    with patch.dict(router_module._TOOL_HANDLERS, {"redis_delete": handler}):
        replay = await bridge_client.post(path, json=body, headers=headers)
    assert replay.status_code == 200 and replay.json()["status"] == "approval_required"
    handler.assert_awaited_once()  # only the first use ran


@pytest.mark.asyncio
async def test_a_request_with_no_credential_is_still_refused_by_the_router(bridge_client):
    response = await bridge_client.post("/api/redis/mcp/redis_get", json={"arguments": ARGS})
    assert response.status_code == 401  # contrast: the bridge request is authenticated by the dispatcher's JWT


@pytest.mark.parametrize("user_id", [None, ""])
def test_minting_without_a_user_is_refused_with_the_reason_and_a_bound_call_mints(user_id):
    """#23347: no verified user, no grant; the log names the tool and the reason, never the arguments."""
    with patch.object(grant_module.logger, "warning") as warned:
        assert mint_grant("redis_get", {"key": "secret-value"}, user_id=user_id, session_id=SESSION) is None
        assert mint_grant("redis_get", ARGS, user_id="a1", session_id=SESSION)
    warned.assert_called_once()
    assert warned.call_args.args[1:] == ("redis_get", grant_module.UNBOUND_REFUSAL)


@pytest.mark.asyncio
async def test_an_approved_call_with_no_user_is_refused_with_the_reason_and_never_sent():
    with patch("services.mcp_dispatch.get_http_client") as client:
        result = await MCPDispatcher()._call_bridge(
            "redis_delete", "redis_mcp", "/api/redis/mcp/redis_delete", ARGS, person_approved=True
        )
    assert result == {"success": False, "result": grant_module.UNBOUND_REFUSAL, "bridge": "redis_mcp"}
    client.assert_not_called()
