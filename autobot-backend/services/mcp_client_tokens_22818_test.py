# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""MCP client tokens are stored as a digest, and a token of the older form never stops working (#22818)."""

import json
from unittest.mock import AsyncMock, patch

import fakeredis
import fakeredis.aioredis
import pytest

from autobot_shared.content_digest import content_digest
from mcp_server import autobot_server
from mcp_server.autobot_server import AutoBotMCPServer
from services import mcp_client_tokens as tokens

RAW = "raw-token-value-22818"
TOKEN_ID = "tok-1"
OLD_KEY = f"mcp:token:by_secret:{RAW}"
OLD_ID_KEY = f"mcp:token:id:{TOKEN_ID}"


def _record(**fields) -> dict:
    base = {"token_id": TOKEN_ID, "scopes": ["kb"], "label": "Editor", "created_at": 1.0, "last_used": None}
    return {**base, **fields}


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def store(server):
    """A second, blocking client of the same store: what another process sees and does."""
    return fakeredis.FakeRedis(server=server, decode_responses=True)


@pytest.fixture
def redis(server):
    return fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)


def _plant_old(store, raw: str = RAW, token_id: str = TOKEN_ID) -> None:
    """A token as it was written before #22818."""
    store.set(f"mcp:token:by_secret:{raw}", json.dumps(_record(token_id=token_id)))
    store.set(f"mcp:token:id:{token_id}", raw)
    store.sadd("mcp:tokens:index", token_id)


def _everything(store) -> str:
    """Every key and every value in the store."""
    parts = []
    for key in store.keys("*"):
        value = store.smembers(key) if store.type(key) == "set" else store.get(key)
        parts += [key, str(value)]
    return "\n".join(parts)


@pytest.mark.asyncio
async def test_no_key_or_value_holds_the_secret_of_a_new_token(redis, store):
    await tokens.store_token(redis, RAW, _record())
    assert (await tokens.use_token(redis, RAW))["scopes"] == ["kb"]

    assert content_digest(RAW) in _everything(store)
    assert RAW not in _everything(store)


@pytest.mark.asyncio
async def test_what_is_stored_is_not_itself_a_token(redis, store):
    await tokens.store_token(redis, RAW, _record())
    for stored in (content_digest(RAW), store.get(OLD_ID_KEY)):
        assert await tokens.use_token(redis, stored) is None


@pytest.mark.asyncio
async def test_an_old_token_works_as_it_is_and_nothing_changes_its_form(redis, store):
    _plant_old(store)

    assert (await tokens.use_token(redis, RAW))["last_used"] is not None
    assert [r["token_id"] for r in await tokens.list_tokens(redis)] == [TOKEN_ID]

    assert await tokens.older_form_ids(redis) == [TOKEN_ID]
    assert store.get(OLD_ID_KEY) == RAW and store.exists(OLD_KEY)


@pytest.mark.asyncio
async def test_a_rekeyed_token_works_and_leaves_no_secret(redis, store):
    _plant_old(store)

    assert await tokens.rekey_token(redis, TOKEN_ID) == "rekeyed"

    assert RAW not in _everything(store)
    assert (await tokens.use_token(redis, RAW))["token_id"] == TOKEN_ID
    assert [r["token_id"] for r in await tokens.list_tokens(redis)] == [TOKEN_ID]
    before = _everything(store)
    assert await tokens.rekey_token(redis, TOKEN_ID) == "unchanged"  # a second run finds nothing to do
    assert _everything(store) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("method, call", [("get", 1), ("set", 0)])
async def test_a_token_that_is_rekeyed_while_it_is_checked_is_still_accepted(redis, store, monkeypatch, method, call):
    """The move lands after the digest was asked, or after the older record was read and before it is stamped."""
    _plant_old(store)
    real = getattr(redis, method)
    calls = []

    async def moved_first(*args, **kwargs):
        calls.append(args)
        if len(calls) == call + 1:
            monkeypatch.setattr(redis, method, real)
            assert await tokens.rekey_token(redis, TOKEN_ID) == "rekeyed"
        return await real(*args, **kwargs)

    monkeypatch.setattr(redis, method, moved_first)

    assert (await tokens.use_token(redis, RAW))["token_id"] == TOKEN_ID
    assert not store.exists(OLD_KEY)


def _during_the_move(monkeypatch, act) -> None:
    """Run *act* between the read and the write of a re-key (the digest key is named there)."""
    real = tokens._digest_record_key
    monkeypatch.setattr(tokens, "_digest_record_key", lambda digest: act() or real(digest))


@pytest.mark.asyncio
async def test_a_token_in_constant_use_keeps_its_older_form_and_works(redis, store, monkeypatch):
    _plant_old(store)
    uses = iter(range(100))
    with monkeypatch.context() as busy:
        _during_the_move(busy, lambda: store.set(OLD_KEY, json.dumps(_record(last_used=next(uses)))) and None)
        assert await tokens.rekey_token(redis, TOKEN_ID) == "busy"

    assert store.get(OLD_ID_KEY) == RAW
    assert (await tokens.use_token(redis, RAW))["token_id"] == TOKEN_ID


@pytest.mark.asyncio
async def test_a_token_that_is_revoked_during_the_move_stays_revoked(redis, store, monkeypatch):
    _plant_old(store)
    _during_the_move(monkeypatch, lambda: store.delete(OLD_KEY, OLD_ID_KEY) and None)

    assert await tokens.rekey_token(redis, TOKEN_ID) == "unchanged"
    assert await tokens.use_token(redis, RAW) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["old", "new", "both"])
async def test_a_revoke_removes_every_form(redis, store, form):
    if form != "old":
        await tokens.store_token(redis, RAW, _record())
    if form != "new":
        _plant_old(store)

    assert await tokens.remove_token(redis, TOKEN_ID) is True

    assert store.keys("*") == []
    assert await tokens.use_token(redis, RAW) is None
    assert await tokens.remove_token(redis, TOKEN_ID) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["old", "new"])
async def test_a_token_that_is_not_in_the_list_is_refused(redis, store, form):
    if form == "old":
        _plant_old(store)
    else:
        await tokens.store_token(redis, RAW, _record())
    assert (await tokens.use_token(redis, RAW))["token_id"] == TOKEN_ID
    store.srem("mcp:tokens:index", TOKEN_ID)
    store.delete(OLD_ID_KEY)
    before = _everything(store)

    assert await tokens.use_token(redis, RAW) is None
    assert await tokens.list_tokens(redis) == []
    assert _everything(store) == before  # refused without a stamp, and nothing is deleted


@pytest.mark.asyncio
async def test_sign_in_and_rate_limit_use_the_one_digest(redis, store):
    await tokens.store_token(redis, RAW, _record())
    window = AsyncMock(return_value=True)
    with (
        patch.object(autobot_server, "get_async_redis_client", AsyncMock(return_value=redis)),
        patch.object(autobot_server._post_auth_limiter, "acquire_window", window),
    ):
        answer = await AutoBotMCPServer().handle_request("tools/list", {}, f"{RAW}:kb")

    assert "result" in answer
    assert window.await_args.args[0] == content_digest(f"{RAW}:kb")
    assert store.exists(f"mcp:token:by_digest:{content_digest(RAW)}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "client",
    [
        AsyncMock(return_value=None),
        AsyncMock(side_effect=ConnectionError("down")),
        AsyncMock(return_value=AsyncMock(get=AsyncMock(side_effect=ConnectionError("down")))),
    ],
    ids=["no client", "no connection", "no read"],
)
async def test_a_lookup_that_cannot_read_redis_refuses(client):
    with patch.object(autobot_server, "get_async_redis_client", client):
        answer = await AutoBotMCPServer().handle_request("tools/list", {}, f"{RAW}:kb")
    assert answer["error"]["code"] == -32001
