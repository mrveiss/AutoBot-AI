# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a remote approval target holds only while what it was verified from still backs it.

Definite loss drops the target; a failure to find out refuses this call and keeps it; a newer registration survives.
"""

from unittest.mock import AsyncMock, patch

import pytest

from services import remote_approval_routing as routing_module
from services.remote_approval_routing import RemoteApprovalRouting, RemoteTarget
from services.slack_identity import SlackIdentity, SlackUnavailable

SID = "s-1"
KEY = f"approval:remote:{SID}"
BOUND = RemoteTarget("slack", "C1", ("U1",), bound_secret_id="sec", bound_owner_id="own", bound_version="v1")
SAME = SlackIdentity(team_id="T", user_id="U1", secret_version="v1")


class FakeRedis:
    def __init__(self):
        self.hashes = {}

    async def hset(self, key, mapping):
        self.hashes[key] = {k: v.encode() for k, v in mapping.items()}

    async def expire(self, key, ttl):
        return True

    async def delete(self, key):
        self.hashes.pop(key, None)

    async def hgetall(self, key):
        return {k.encode(): v for k, v in self.hashes.get(key, {}).items()}

    async def eval(self, script, numkeys, key, secret_id, version, senders):
        stored = self.hashes.get(key, {})
        current = tuple(stored.get(f, b"").decode() for f in ("bound_secret_id", "bound_version", "allowed_senders"))
        if current != (secret_id, version, senders):
            return 0
        del self.hashes[key]
        return 1


@pytest.fixture
def redis():
    fake = FakeRedis()
    with patch.object(routing_module, "get_async_redis_client", AsyncMock(return_value=fake)):
        yield fake


def _binding(result):
    effect = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
    return patch("services.secret_binding.binding_holds", AsyncMock(**effect))


def _confirm(result):
    effect = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
    return patch("services.slack_identity.confirm_slack_identity", AsyncMock(**effect))


async def _register(target=BOUND):
    assert await RemoteApprovalRouting().set_remote(SID, target)


@pytest.mark.asyncio
async def test_an_unbound_target_naming_senders_does_not_hold_and_is_dropped(redis):
    await _register(RemoteTarget("slack", "C1", ("U1",)))
    assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes == {}


@pytest.mark.asyncio
async def test_contrast_an_unbound_target_naming_nobody_holds(redis):
    await _register(RemoteTarget("slack", "C1", ()))
    assert await RemoteApprovalRouting().target_for(SID) is not None


@pytest.mark.asyncio
async def test_a_transient_binding_error_refuses_this_call_but_keeps_the_target(redis):
    await _register()
    with _binding(OSError("db busy")), _confirm(SAME):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert KEY in redis.hashes


@pytest.mark.asyncio
async def test_a_definite_mismatch_drops_the_target(redis):
    await _register()
    with _binding(False), _confirm(SAME):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes == {}


@pytest.mark.asyncio
async def test_a_newer_registration_made_during_the_check_survives(redis):
    await _register()
    newer = RemoteTarget("slack", "C2", ("U9",), bound_secret_id="sec2", bound_owner_id="own", bound_version="v7")

    async def _stale_then_reregister(*_args):
        await _register(newer)
        return False

    with patch("services.secret_binding.binding_holds", _stale_then_reregister):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes[KEY]["bound_secret_id"] == b"sec2"


@pytest.mark.asyncio
async def test_a_revoked_token_drops_the_target(redis):
    await _register()
    with _binding(True), _confirm(None):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes == {}


@pytest.mark.asyncio
async def test_a_different_slack_user_than_the_registered_sender_drops_the_target(redis):
    await _register()
    other = SlackIdentity(team_id="T", user_id="U2", secret_version="v1")
    with _binding(True), _confirm(other):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes == {}


@pytest.mark.asyncio
async def test_a_slack_outage_refuses_this_call_but_keeps_the_target(redis):
    await _register()
    with _binding(True), _confirm(SlackUnavailable("HTTP 503")):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert KEY in redis.hashes


@pytest.mark.asyncio
async def test_contrast_a_confirmed_sender_holds(redis):
    await _register()
    with _binding(True), _confirm(SAME):
        target = await RemoteApprovalRouting().target_for(SID)
    assert target.allowed_senders == ("U1",)
