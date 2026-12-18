# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack identity is only what Slack reports for the person's own stored user token."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import slack_identity as module


def _response(body, status=200):
    return SimpleNamespace(status=status, json=AsyncMock(return_value=body))


def _http(body, status=200):
    seen = {}

    @asynccontextmanager
    async def tracked_request(method, url, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        yield _response(body, status)

    return SimpleNamespace(tracked_request=tracked_request), seen


class FakeRedis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value


@pytest.fixture
def redis():
    fake = FakeRedis()
    with patch.object(module, "get_async_redis_client", AsyncMock(return_value=fake)):
        yield fake


def _store(token="xoxp-1", error=None):
    load = AsyncMock(side_effect=error) if error else AsyncMock(return_value={"token": token})
    return patch.object(module, "get_credential_store", return_value=SimpleNamespace(load=load)), load


GOOD = {"ok": True, "team_id": "T1", "user_id": "U1"}


async def _verify(body, status=200):
    http, seen = _http(body, status)
    store, load = _store()
    with store, patch.object(module, "get_http_client", return_value=http):
        return await module.verified_slack_identity("owner", "sec"), seen, load


@pytest.mark.asyncio
async def test_a_user_token_resolves_to_its_slack_user_through_guarded_egress(redis):
    identity, seen, load = await _verify(GOOD)
    assert identity == module.SlackIdentity(team_id="T1", user_id="U1")
    assert seen["guard_egress"] is module.VENDOR_API_EGRESS
    assert seen["headers"] == {"Authorization": "Bearer xoxp-1"}
    assert load.await_args.args[-1] == "owner"


@pytest.mark.asyncio
async def test_a_bot_token_is_refused(redis):
    identity, _, _ = await _verify({**GOOD, "bot_id": "B1"})
    assert identity is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{"ok": False, "error": "invalid_auth"}, {"ok": True}, [], {"ok": True, "team_id": "T"}]
)
async def test_a_failed_or_incomplete_auth_test_is_refused(redis, body):
    assert (await _verify(body))[0] is None


@pytest.mark.asyncio
async def test_a_non_200_is_refused(redis):
    assert (await _verify(GOOD, status=500))[0] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError("not yours"), LookupError("gone")])
async def test_a_credential_that_is_not_the_callers_never_reaches_slack(redis, error):
    store, _ = _store(error=error)
    http = MagicMock()
    with store, patch.object(module, "get_http_client", http):
        assert await module.verified_slack_identity("other", "sec") is None
    http.assert_not_called()


@pytest.mark.asyncio
async def test_a_verified_identity_is_cached_so_slack_is_asked_once(redis):
    await _verify(GOOD)
    store, load = _store()
    with store, patch.object(module, "get_http_client", MagicMock()):
        assert (await module.verified_slack_identity("owner", "sec")).user_id == "U1"
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_contrast_a_refusal_is_not_cached(redis):
    await _verify({**GOOD, "bot_id": "B1"})
    assert redis.data == {}


@pytest.mark.asyncio
async def test_empty_ids_resolve_nothing(redis):
    assert await module.verified_slack_identity("", "sec") is None
    assert await module.verified_slack_identity("owner", "") is None
