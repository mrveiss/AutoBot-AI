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
from services import slack_identity as identity_module
from services.remote_approval import DeliveredApproval, reply_is_authorised
from services.remote_approval_routing import RemoteApprovalRouting, deliver_approval
from services.slack_identity import SlackIdentity, SlackUnavailable
from testkit.fake_remote_routing_redis import FakeRedis

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
GW = "any.destination:hint-1"
URL = f"/api/chat/sessions/{SID}/remote-approval"
OWNER = "owner-1"
_SLACK_NAME = "connector:slack:7c0f2f0e-0000-4000-8000-000000000001:auth"
VERIFIED = SlackIdentity(team_id="T1", user_id="U_OWNER", secret_version="v1")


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
        patch.object(route, "confirm_slack_identity", AsyncMock(return_value=VERIFIED)),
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
    with patch.object(route, "confirm_slack_identity", AsyncMock(return_value=None)):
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


def test_a_slack_outage_is_a_retryable_503_that_registers_nothing(client, redis):
    with patch.object(route, "confirm_slack_identity", AsyncMock(side_effect=SlackUnavailable("HTTP 503"))):
        response = client.put(URL, json=_body())
    assert response.status_code == 503
    assert response.json()["detail"] == route._UNAVAILABLE_DETAIL
    assert "xoxp" not in response.json()["detail"] and "sec-1" not in response.json()["detail"]
    assert redis.hashes == {}


def test_contrast_a_definite_refusal_is_still_the_fixed_409(client):
    with patch.object(route, "confirm_slack_identity", AsyncMock(return_value=None)):
        response = client.put(URL, json=_body())
    assert (response.status_code, response.json()["detail"]) == (409, route._UNVERIFIED_DETAIL)


#: The real accessor, bound at import, before the ``client`` fixture replaces the module attribute with a mock.
_REAL_CONFIRM = identity_module.confirm_slack_identity


def _real_identity(version, load_error=None):
    """Run the real accessor with only its stores faked: *version* None means not the caller's (or gone)."""
    load = AsyncMock(side_effect=load_error) if load_error else AsyncMock(return_value={"token": "xoxp-1"})
    return (
        patch.object(route, "confirm_slack_identity", _REAL_CONFIRM),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        patch.object(identity_module, "slack_token_version", AsyncMock(return_value=version)),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
    )


def _put_with(client, patches):
    with patches[0], patches[1], patches[2], patches[3]:
        return client.put(URL, json=_body())


def test_a_foreign_secret_answers_409_whether_or_not_its_stored_value_is_corrupt(client):
    """The owner check runs on metadata before any decrypt, so a foreign secret's state cannot be told apart."""
    valid = _put_with(client, _real_identity(None))
    corrupt = _put_with(client, _real_identity(None, load_error=ValueError("bad json")))
    assert (valid.status_code, corrupt.status_code) == (409, 409)
    assert valid.json()["detail"] == corrupt.json()["detail"] == route._UNVERIFIED_DETAIL


def test_an_own_secret_that_cannot_be_decrypted_is_a_503_not_a_409(client):
    response = _put_with(client, _real_identity("v1", load_error=ValueError("bad json")))
    assert response.status_code == 503


def test_a_secret_store_error_is_a_503(client):
    patches = _real_identity("v1")
    with patch.object(identity_module, "slack_token_version", AsyncMock(side_effect=OSError("db busy"))):
        with patches[0], patches[1], patches[3]:
            assert client.put(URL, json=_body()).status_code == 503


def _real_metadata(row):
    """The real accessor and the real owner check; only the secrets table and the credential store are faked."""
    load = AsyncMock(side_effect=AssertionError("a secret that is not the caller's must never be loaded"))
    service = MagicMock(get_secret=MagicMock(return_value=row))
    patches = (
        patch.object(route, "confirm_slack_identity", _REAL_CONFIRM),
        patch.object(identity_module, "get_async_redis_client", AsyncMock(return_value=None)),
        patch("services.secret_binding.get_secrets_service", return_value=service),
        patch("services.secret_binding.served_vault_stamp", AsyncMock(return_value="")),
        patch.object(identity_module, "get_credential_store", return_value=MagicMock(load=load)),
    )
    return patches, load


def _put_real(client, row):
    patches, load = _real_metadata(row)
    with patches[0], patches[1], patches[2], patches[3]:
        response = client.put(URL, json=_body())
    return response, load


def test_a_foreign_secret_is_refused_before_its_credential_is_loaded(client):
    """Pins the real order: the owner check on metadata runs before any decrypt, so nothing leaks either way."""
    row = {"id": "sec-1", "name": _SLACK_NAME, "created_by": "someone-else", "updated_at": "t1"}
    response, load = _put_real(client, row)
    assert (response.status_code, response.json()["detail"]) == (409, route._UNVERIFIED_DETAIL)
    load.assert_not_awaited()


def test_a_nonexistent_secret_is_refused_the_same_way_and_never_loaded(client):
    response, load = _put_real(client, None)
    assert (response.status_code, response.json()["detail"]) == (409, route._UNVERIFIED_DETAIL)
    load.assert_not_awaited()
