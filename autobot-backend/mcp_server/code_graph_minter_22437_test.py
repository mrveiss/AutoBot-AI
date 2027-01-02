# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A code tool checks the person who minted the token at each call (#22437).

The real server, token store and source check run; the account's role, the source and the graph are given.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fakeredis
import fakeredis.aioredis
import pytest

from api.codebase_analytics import code_graph_queries as cgq
from api.codebase_analytics.source_models import SourceAccess
from mcp_server.autobot_server import AutoBotMCPServer
from mcp_server.code_graph_tools import _MINTER_REFUSED, MINTED_BY
from services import mcp_admin_access
from services.mcp_admin_access import current_role_of
from services.mcp_client_tokens import store_token
from testkit.fake_graph_collection import SOURCE, FakeGraphCollection, sample_records

MINTER = "0b7c8e52-2f0a-4a53-9f0e-6b0d5b1f2437"
RAW = "raw-token-value-22437"
TOOLS = {
    "code.resolve_symbol": {"symbol": "target"},
    "code.affected": {"symbol": "target"},
    "code.similar": {"code": "def f(): pass"},
}
NOT_FOUND = {"error": "Code source not found", "source_id": SOURCE}
REFUSED = {"error": _MINTER_REFUSED, "source_id": SOURCE}


@pytest.fixture
def world():
    """What a test sets: the minter's role now, and the owner of the (private) source."""
    redis = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    graph = FakeGraphCollection(sample_records(source_id=SOURCE))
    source = SimpleNamespace(clone_path=None, owner_id=MINTER, access=SourceAccess.PRIVATE, shared_with=[])
    role = AsyncMock(return_value="admin")
    with (
        patch("mcp_server.autobot_server.get_async_redis_client", AsyncMock(return_value=redis)),
        patch("services.mcp_admin_access.current_role_of", role),
        patch("api.codebase_analytics.source_storage.get_source", AsyncMock(return_value=source)),
        patch.object(cgq, "get_existing_code_graph_collection", return_value=graph),
        patch.object(cgq, "find_similar_code", AsyncMock(return_value=[{"pattern_id": "p1"}])) as similar,
    ):
        yield SimpleNamespace(redis=redis, graph=graph, source=source, role=role, similar=similar)


async def _token(world, **fields) -> None:
    await store_token(world.redis, RAW, {"token_id": "tok-1", "scopes": ["code"], "created_at": 1.0, **fields})


async def _call(name: str) -> dict:
    params = {"name": name, "arguments": {"source_id": SOURCE, **TOOLS[name]}}
    answer = await AutoBotMCPServer().handle_request("tools/call", params, f"{RAW}:code", req_id=1)
    return json.loads(answer["result"]["content"][0]["text"])


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", None], ids=["lost the role", "account gone"])
@pytest.mark.parametrize("name", sorted(TOOLS))
async def test_a_minter_who_lost_the_role_is_refused_and_an_administrator_is_served(world, name, role):
    await _token(world, minted_by=MINTER)
    assert "error" not in await _call(name)

    world.role.return_value = role
    reads, searches = world.graph.reads, world.similar.await_count
    assert await _call(name) == REFUSED
    assert (world.graph.reads, world.similar.await_count) == (reads, searches)
    world.role.assert_awaited_with(MINTER)


@pytest.mark.asyncio
async def test_an_account_that_cannot_be_read_is_refused_without_a_claim_about_the_person(world):
    await _token(world, minted_by=MINTER)
    world.role.side_effect = current_role_of  # the real one, on an account store that does not answer
    unread = AsyncMock(side_effect=ConnectionError("down"))
    with patch("services.workflow_automation.command_step.current_role", unread):
        answer = await _call("code.affected")
    unread.assert_awaited_once_with(MINTER)
    assert answer == REFUSED and world.graph.reads == 0
    assert "could not be confirmed" in answer["error"] and "no longer" not in answer["error"]


@pytest.mark.asyncio
async def test_an_administrator_does_not_read_the_private_source_of_another(world):
    await _token(world, minted_by=MINTER)
    world.source.owner_id = "someone-else"
    assert await _call("code.affected") == NOT_FOUND
    assert world.graph.reads == 0


@pytest.mark.asyncio
async def test_a_token_that_names_no_minter_reads_only_sources_without_an_owner(world):
    await _token(world)
    assert await _call("code.affected") == NOT_FOUND
    world.source.owner_id = None
    assert "error" not in await _call("code.affected")
    world.role.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_minter_of_one_request_is_not_kept_for_the_next(world):
    await _token(world, minted_by=MINTER)
    await _call("code.affected")
    assert MINTED_BY.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("held, allowed", [("admin", True), ("superadmin", True), ("user", False), (None, False)])
async def test_administrator_now_asks_the_account(held, allowed):
    with patch.object(mcp_admin_access, "current_role_of", AsyncMock(return_value=held)):
        assert await mcp_admin_access.administrator_now(MINTER) is allowed
        assert await mcp_admin_access.administrator_now(None) is False


@pytest.mark.asyncio
async def test_with_authentication_off_every_caller_is_an_administrator():
    role = AsyncMock(return_value=None)
    with (
        patch("auth_middleware.get_auth_middleware", return_value=SimpleNamespace(enable_auth=False)),
        patch.object(mcp_admin_access, "current_role_of", role),
    ):
        assert await mcp_admin_access.administrator_now("admin") is True
    role.assert_not_awaited()
