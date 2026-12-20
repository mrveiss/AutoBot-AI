# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a Slack identity is only what Slack reports for the person's own stored user token."""

import asyncio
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
# A stalled call that the deadline should end must not hang the job when that deadline is missing.
_REGRESSION_BOUND_SECONDS = 5


def _version(value="v1"):
    return patch.object(module, "slack_token_version", AsyncMock(return_value=value))


async def _verify(body, status=200, token="xoxp-1", version="v1"):
    http, seen = _http(body, status)
    store, load = _store(token=token)
    with store, _version(version), patch.object(module, "get_http_client", return_value=http):
        return await module.verified_slack_identity("owner", "sec"), seen, load


@pytest.mark.asyncio
async def test_a_user_token_resolves_to_its_slack_user_through_guarded_egress(redis):
    identity, seen, load = await _verify(GOOD)
    assert identity == module.SlackIdentity(team_id="T1", user_id="U1", secret_version="v1")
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
    with store, _version(), patch.object(module, "get_http_client", http):
        assert await module.verified_slack_identity("other", "sec") is None
    http.assert_not_called()


@pytest.mark.asyncio
async def test_a_verified_identity_is_cached_so_slack_is_asked_once(redis):
    await _verify(GOOD)
    store, load = _store()
    http = MagicMock()
    with store, _version(), patch.object(module, "get_http_client", http):
        assert (await module.verified_slack_identity("owner", "sec")).user_id == "U1"
    load.assert_not_awaited()
    http.assert_not_called()


@pytest.mark.asyncio
async def test_a_cache_hit_after_the_secret_is_deleted_is_refused(redis):
    await _verify(GOOD)
    store, load = _store()
    with store, _version(None), patch.object(module, "get_http_client", MagicMock()):
        assert await module.verified_slack_identity("owner", "sec") is None
    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cache_hit_after_a_rotation_verifies_again(redis):
    await _verify(GOOD)
    rotated = {**GOOD, "user_id": "U2"}
    identity, seen, load = await _verify(rotated, version="v2")
    assert (identity.user_id, identity.secret_version) == ("U2", "v2")
    assert seen["url"].endswith("/auth.test")
    load.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("token", ["xoxb-bot", "plain", "xapp-1"])
async def test_a_secret_that_is_not_a_slack_user_token_never_reaches_slack(redis, token):
    http, seen = _http(GOOD)
    store, _ = _store(token=token)
    with store, _version(), patch.object(module, "get_http_client", return_value=http):
        assert await module.verified_slack_identity("owner", "sec") is None
    assert seen == {}


@pytest.mark.parametrize(
    "first,second",
    [(("a:b", "c"), ("a", "b:c")), (("a", "b\0c"), ("a\0b", "c")), (("ab", ""), ("a", "b"))],
)
def test_cache_keys_of_different_pairs_never_collide(first, second):
    assert module._cache_key(*first) != module._cache_key(*second)


def test_contrast_the_same_pair_has_the_same_key():
    assert module._cache_key("o", "s") == module._cache_key("o", "s")


@pytest.mark.asyncio
async def test_contrast_a_refusal_is_not_cached(redis):
    await _verify({**GOOD, "bot_id": "B1"})
    assert redis.data == {}


@pytest.mark.asyncio
async def test_empty_ids_resolve_nothing(redis):
    assert await module.verified_slack_identity("", "sec") is None
    assert await module.verified_slack_identity("owner", "") is None


@pytest.mark.asyncio
async def test_confirm_raises_when_slack_cannot_be_asked_but_verified_just_refuses(redis):
    with pytest.raises(module.SlackUnavailable):
        await _confirm_with(GOOD, status=503)
    assert (await _verify(GOOD, status=503))[0] is None


@pytest.mark.asyncio
async def test_confirm_raises_when_the_credential_store_errors(redis):
    store, _ = _store(error=OSError("db busy"))
    with (
        store,
        _version(),
        patch.object(module, "get_http_client", MagicMock()),
        pytest.raises(module.SlackUnavailable),
    ):
        await module.confirm_slack_identity("owner", "sec")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"ok": False, "error": "token_revoked"}, {**GOOD, "bot_id": "B1"}])
async def test_contrast_confirm_returns_none_for_a_definite_refusal(redis, body):
    assert await _confirm_with(body) is None


async def _confirm_with(body, status=200):
    http, _ = _http(body, status)
    store, _ = _store()
    with store, _version(), patch.object(module, "get_http_client", return_value=http):
        return await module.confirm_slack_identity("owner", "sec")


@pytest.mark.asyncio
async def test_a_rotating_user_token_is_refused_without_asking_slack(redis):
    http, seen = _http(GOOD)
    store, _ = _store(token="xoxe.xoxp-1-abc")
    with store, _version(), patch.object(module, "get_http_client", return_value=http):
        assert await module.verified_slack_identity("owner", "sec") is None
    assert seen == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        "ratelimited",
        "internal_error",
        "fatal_error",
        "service_unavailable",
        "request_timeout",
        "org_login_required",
        "team_added_to_org",
        "never_seen",
    ],
)
async def test_a_transient_or_unknown_ok_false_is_unavailable_not_a_refusal(redis, error):
    with pytest.raises(module.SlackUnavailable):
        await _confirm_with({"ok": False, "error": error})


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, "text", [], {"ok": "yes"}, {}])
async def test_an_unreadable_body_is_unavailable(redis, body):
    with pytest.raises(module.SlackUnavailable):
        await _confirm_with(body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        "invalid_auth",
        "token_revoked",
        "token_expired",
        "account_inactive",
        "not_authed",
        "two_factor_setup_required",
        "enterprise_is_restricted",
    ],
)
async def test_contrast_a_definite_auth_error_is_a_refusal(redis, error):
    assert await _confirm_with({"ok": False, "error": error}) is None


@pytest.mark.asyncio
async def test_ok_without_a_user_id_is_a_refusal(redis):
    assert await _confirm_with({"ok": True, "team_id": "T"}) is None


@pytest.mark.asyncio
async def test_an_existing_secret_with_an_empty_version_is_unavailable_not_gone(redis):
    store, _ = _store()
    with (
        store,
        _version(""),
        patch.object(module, "get_http_client", MagicMock()),
        pytest.raises(module.SlackUnavailable),
    ):
        await module.confirm_slack_identity("owner", "sec")


@pytest.mark.asyncio
async def test_contrast_a_gone_secret_is_a_refusal(redis):
    store, _ = _store()
    with store, _version(None), patch.object(module, "get_http_client", MagicMock()):
        assert await module.confirm_slack_identity("owner", "sec") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [ValueError("bad json"), UnicodeDecodeError("utf-8", b"x", 0, 1, "bad"), KeyError("k")]
)
async def test_an_undecodable_or_undecryptable_secret_is_unavailable_not_a_refusal(redis, error):
    store, _ = _store(error=error)
    with (
        store,
        _version(),
        patch.object(module, "get_http_client", MagicMock()),
        pytest.raises(module.SlackUnavailable),
    ):
        await module.confirm_slack_identity("owner", "sec")


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [LookupError("gone"), PermissionError("not yours")])
async def test_contrast_a_missing_or_foreign_secret_is_still_a_definite_refusal(redis, error):
    store, _ = _store(error=error)
    with store, _version(), patch.object(module, "get_http_client", MagicMock()):
        assert await module.confirm_slack_identity("owner", "sec") is None


def test_the_auth_test_timeout_is_registered():
    import autobot_shared.env_registry  # noqa: F401 - importing it registers every sibling
    from autobot_shared.env_registry_core import REGISTRY

    assert "AUTOBOT_SLACK_AUTH_TEST_TIMEOUT_SECONDS" in REGISTRY


def test_the_auth_test_timeout_defaults_and_is_overridden_from_the_environment(monkeypatch):
    name = "AUTOBOT_SLACK_AUTH_TEST_TIMEOUT_SECONDS"
    monkeypatch.delenv(name, raising=False)
    assert module.auth_test_timeout_seconds() == 15.0
    monkeypatch.setenv(name, "20")
    assert module.auth_test_timeout_seconds() == 20.0


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "junk"])
def test_a_timeout_that_would_disable_the_deadline_falls_back_to_the_default(monkeypatch, raw):
    monkeypatch.setenv("AUTOBOT_SLACK_AUTH_TEST_TIMEOUT_SECONDS", raw)
    assert module.auth_test_timeout_seconds() == 15.0


@pytest.mark.asyncio
async def test_a_rotation_during_verification_is_unavailable_and_binds_nothing(redis):
    http, _ = _http(GOOD)
    store, _ = _store()
    versions = AsyncMock(side_effect=["v1", "v2"])
    with (
        store,
        patch.object(module, "slack_token_version", versions),
        patch.object(module, "get_http_client", return_value=http),
        pytest.raises(module.SlackUnavailable),
    ):
        await module.confirm_slack_identity("owner", "sec")
    assert redis.data == {}


@pytest.mark.asyncio
async def test_a_failing_cache_client_degrades_to_an_uncached_verification():
    http, seen = _http(GOOD)
    store, load = _store()
    with (
        patch.object(module, "get_async_redis_client", AsyncMock(side_effect=ConnectionError("down"))),
        store,
        _version(),
        patch.object(module, "get_http_client", return_value=http),
    ):
        identity = await module.confirm_slack_identity("owner", "sec")
    assert identity.user_id == "U1"
    assert seen["url"].endswith("/auth.test")
    load.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_guard_that_stalls_before_the_request_still_ends_at_the_deadline(redis):
    """The egress guard's DNS check runs before the request; the deadline must cover it, not only the HTTP call."""
    never = asyncio.Event()

    @asynccontextmanager
    async def stalled_request(method, url, **kwargs):
        await never.wait()  # an occupied executor: the guard never hands over to the request
        yield _response(GOOD)

    store, _load = _store()
    http = SimpleNamespace(tracked_request=stalled_request)
    with store, _version(), patch.object(module, "get_http_client", return_value=http):
        with patch.object(module, "_AUTH_TEST_TIMEOUT_SECONDS", 0.01), pytest.raises(module.SlackUnavailable):
            # The outer bound makes a missing deadline fail here instead of hanging the job.
            # confirm_slack_identity, not verified_slack_identity: the latter turns SlackUnavailable into None.
            await asyncio.wait_for(module.confirm_slack_identity("owner", "sec"), _REGRESSION_BOUND_SECONDS)


@pytest.mark.asyncio
async def test_an_auth_test_cancelled_by_its_deadline_leaves_the_http_active_counter_unchanged():
    """Through the real ``_auth_test`` deadline and the real manager: the slot taken for the request is released."""
    from autobot_shared.http_client import HTTPClientManager

    client = HTTPClientManager()
    never = asyncio.Event()  # never set: the request is pending until the deadline cancels it

    async def pending_request(*_args, **_kwargs):
        await never.wait()

    fake_session = AsyncMock()
    fake_session.request = pending_request
    with (
        patch.object(client, "get_session", AsyncMock(return_value=fake_session)),
        patch.object(client, "_adjust_pool_size", AsyncMock(return_value=None)),
        patch("autobot_shared.http_client_manager.apply_egress_guard", AsyncMock(return_value=None)),
        patch.object(module, "get_http_client", return_value=client),
        patch.object(module, "_AUTH_TEST_TIMEOUT_SECONDS", 0.01),
    ):
        baseline = client._active_requests
        with pytest.raises(module.SlackUnavailable):
            await module._auth_test("xoxp-1")
        assert client._active_requests == baseline
