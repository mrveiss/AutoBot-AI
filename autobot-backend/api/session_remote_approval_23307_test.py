# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: a session owner registers a remote approval target; only the verified Slack identity may answer it.

The route runs through the real FastAPI dependency chain and the real ``RemoteApprovalRouting`` over an in-memory
Redis stand-in, so "registered" is read back from the same store the approval consumers read.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_loop.slack_hook as slack_hook
import api.chat_session_sharing as sharing
import api.session_remote_approval as route
from services import remote_approval_routing as routing_module
from services.remote_approval import DeliveredApproval, reply_is_authorised
from services.remote_approval_routing import RemoteApprovalRouting, deliver_approval
from services.slack_identity import SlackIdentity

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
GW = "any.destination:hint-1"
URL = f"/api/chat/sessions/{SID}/remote-approval"
OWNER = "owner-1"
VERIFIED = SlackIdentity(team_id="T1", user_id="U_OWNER", secret_version="v1")


class _Pipe:
    """A MULTI/EXEC stand-in: queued commands apply together on execute()."""

    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def delete(self, key):
        self._ops.append(lambda: self._redis.hashes.pop(key, None))
        return self

    def hset(self, key, mapping):
        self._ops.append(lambda: self._redis.hashes.__setitem__(key, {k: v.encode() for k, v in mapping.items()}))
        return self

    def expire(self, key, ttl):
        self._ops.append(lambda: self._redis.ttls.__setitem__(key, ttl))
        return self

    async def execute(self):
        for op in self._ops:
            op()
        self._redis.transactions += 1
        return [True] * len(self._ops)


class FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.ttls = {}
        self.transactions = 0

    def pipeline(self, transaction=True):
        return _Pipe(self)

    async def hset(self, key, mapping):
        self.hashes[key] = {k: v.encode() for k, v in mapping.items()}

    async def expire(self, key, ttl):
        return True

    async def delete(self, key):
        self.hashes.pop(key, None)

    async def hgetall(self, key):
        return {k.encode(): v for k, v in self.hashes.get(key, {}).items()}

    async def eval(self, script, numkeys, key, secret_id, version, senders, reason, ttl):
        stored = self.hashes.get(key, {})
        current = tuple(stored.get(f, b"").decode() for f in ("bound_secret_id", "bound_version", "allowed_senders"))
        if current != (secret_id, version, senders):
            return 0
        self.hashes[key] = {"revoked": reason.encode()}
        return 1


def _ownership(reason="owner_match"):
    return {"authorized": True, "user_data": {"user_id": OWNER, "username": "alice"}, "reason": reason}


@pytest.fixture
def redis():
    fake = FakeRedis()
    with patch.object(routing_module, "get_async_redis_client", AsyncMock(return_value=fake)):
        yield fake


@pytest.fixture
def client(redis):
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    with (
        patch.object(sharing, "validate_session_ownership", AsyncMock(return_value=_ownership())),
        patch.object(route, "verified_slack_identity", AsyncMock(return_value=VERIFIED)),
        patch("services.secret_binding.binding_holds", AsyncMock(return_value=True)),
        patch("services.slack_identity.confirm_slack_identity", AsyncMock(return_value=VERIFIED)),
    ):
        yield TestClient(app)


def _body(**extra):
    return {"secret_id": "sec-1", "channel_id": GW, **extra}


def test_owner_registers_reads_and_clears(client):
    assert client.put(URL, json=_body()).status_code == 200
    got = client.get(URL).json()["data"]
    assert (got["registered"], got["platform"], got["channel_id"]) == (True, "slack", GW)
    assert client.delete(URL).status_code == 200
    assert client.get(URL).json()["data"]["registered"] is False


@pytest.mark.parametrize("reason", ["shared_access", "org_admin", "log_only_mode"])
def test_non_owner_cannot_register_or_clear_and_nothing_is_written(client, redis, reason):
    with patch.object(sharing, "validate_session_ownership", AsyncMock(return_value=_ownership(reason))):
        assert client.put(URL, json=_body()).status_code == 403
        assert client.delete(URL).status_code == 403
        assert client.get(URL).status_code == 403
    assert redis.hashes == {}


def test_contrast_non_owner_does_not_clear_an_owners_target(client, redis):
    client.put(URL, json=_body())
    with patch.object(sharing, "validate_session_ownership", AsyncMock(return_value=_ownership("shared_access"))):
        client.delete(URL)
    assert client.get(URL).json()["data"]["registered"] is True


def test_body_allowed_senders_is_ignored_the_verified_id_is_used(client, redis):
    assert client.put(URL, json=_body(allowed_senders=["U_ATTACKER"])).status_code == 200
    assert redis.hashes[f"approval:remote:{SID}"]["allowed_senders"] == b"U_OWNER"


def test_no_verified_identity_is_409_and_registers_nothing(client, redis):
    with patch.object(route, "verified_slack_identity", AsyncMock(return_value=None)):
        response = client.put(URL, json=_body())
    assert response.status_code == 409
    assert "xoxp-" in response.json()["detail"]
    assert redis.hashes == {}


def test_channel_id_is_a_shape_validated_hint_not_checked_against_any_session(client):
    response = client.put(URL, json=_body(channel_id="C0123456789"))
    assert response.status_code == 200
    assert "destination hint only" in response.json()["data"]["answer_authority"]


@pytest.mark.parametrize("reason", ["auth_disabled", "enforcement_disabled"])
def test_unproven_owner_modes_cannot_register(client, redis, reason):
    with patch.object(sharing, "validate_session_ownership", AsyncMock(return_value=_ownership(reason))):
        assert client.put(URL, json=_body()).status_code == 403
    assert redis.hashes == {}


def test_the_synthetic_dev_user_cannot_register(client, redis):
    dev = {"authorized": True, "user_data": {"user_id": "admin", "auth_disabled": True}, "reason": "owner_match"}
    with patch.object(sharing, "validate_session_ownership", AsyncMock(return_value=dev)):
        assert client.put(URL, json=_body()).status_code == 403
    assert redis.hashes == {}


@pytest.mark.parametrize("secret_id", ["", "a b", "x" * 129, "../etc"])
def test_malformed_secret_id_is_rejected(client, secret_id):
    assert client.put(URL, json=_body(secret_id=secret_id)).status_code == 422


def test_store_down_is_503(client):
    with patch.object(RemoteApprovalRouting, "set_remote", AsyncMock(return_value=False)):
        assert client.put(URL, json=_body()).status_code == 503


@pytest.mark.parametrize("channel_id", ["", "has space", "x" * 129, "a/b"])
def test_malformed_channel_id_is_rejected(client, channel_id):
    assert client.put(URL, json=_body(channel_id=channel_id)).status_code == 422


@pytest.mark.asyncio
async def test_registered_approval_is_mirrored_and_only_the_verified_sender_may_answer(client):
    client.put(URL, json=_body())
    store = MagicMock(record_delivery=AsyncMock(return_value=True), forget=AsyncMock())
    send = AsyncMock(return_value=True)
    assert await deliver_approval(session_id=SID, approval_id="ap-1", body="ok?", send=send, store=store)
    assert send.await_args.kwargs["channel_id"] == GW
    delivery: DeliveredApproval = store.record_delivery.await_args.args[0]
    assert reply_is_authorised(delivery, "slack", GW, "U_OWNER") is True
    assert reply_is_authorised(delivery, "slack", GW, "U_ATTACKER") is False


@pytest.mark.asyncio
async def test_contrast_unregistered_session_is_not_mirrored(redis):
    send = AsyncMock(return_value=True)
    assert await deliver_approval(session_id=SID, approval_id="ap-2", body="ok?", send=send) is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_slack_approvers_returns_the_registered_senders(client):
    client.put(URL, json=_body())
    assert await slack_hook.resolve_slack_approvers(SID) == ("U_OWNER",)


@pytest.mark.asyncio
async def test_contrast_cleared_session_falls_back_to_configured_approvers(client):
    client.put(URL, json=_body())
    client.delete(URL)
    with patch.object(slack_hook.config, "slack_approver_ids", "U9"):
        assert await slack_hook.resolve_slack_approvers(SID) == ("U9",)


@pytest.mark.asyncio
async def test_a_target_stops_holding_when_its_secret_is_deleted_or_rotated(client, redis):
    client.put(URL, json=_body())
    assert redis.hashes[f"approval:remote:{SID}"]["bound_secret_id"] == b"sec-1"
    with patch("services.secret_binding.binding_holds", AsyncMock(return_value=False)):
        assert await RemoteApprovalRouting().target_for(SID) is None
    assert redis.hashes == {f"approval:remote:{SID}": {"revoked": b"backing_lost"}}


@pytest.mark.asyncio
async def test_contrast_a_target_holds_while_its_secret_is_unchanged(client):
    client.put(URL, json=_body())
    holds = AsyncMock(return_value=True)
    with patch("services.secret_binding.binding_holds", holds):
        target = await RemoteApprovalRouting().target_for(SID)
    assert target.allowed_senders == ("U_OWNER",)
    holds.assert_awaited_once_with(OWNER, "sec-1", "v1")


def test_get_reports_unverified_not_no_target_when_the_check_could_not_be_made(client):
    client.put(URL, json=_body())
    with patch("services.secret_binding.binding_holds", AsyncMock(side_effect=OSError("db busy"))):
        data = client.get(URL).json()["data"]
    assert (data["registered"], data["unverified"]) == (False, True)


def test_contrast_get_reports_a_plain_no_target_as_not_unverified(client):
    data = client.get(URL).json()["data"]
    assert (data["registered"], data["unverified"]) == (False, False)


def test_get_reports_revoked_after_the_target_was_dropped(client):
    client.put(URL, json=_body())
    with patch("services.secret_binding.binding_holds", AsyncMock(return_value=False)):
        first = client.get(URL).json()["data"]
        again = client.get(URL).json()["data"]
    assert (first["registered"], first["revoked"]) == (False, True)
    assert (again["registered"], again["revoked"], again["unverified"]) == (False, True, False)


def test_registering_again_after_a_revocation_clears_it(client):
    client.put(URL, json=_body())
    with patch("services.secret_binding.binding_holds", AsyncMock(return_value=False)):
        client.get(URL)
    assert client.put(URL, json=_body()).status_code == 200
    assert client.get(URL).json()["data"]["revoked"] is False
