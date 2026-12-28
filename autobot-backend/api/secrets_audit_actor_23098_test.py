# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A system-secret delete names the service that did it, never a user token riding the request (#23098).

The service route is authorised by the service credential; a user token on the same request must not become the
audit actor, and the fallback actor lookup never names a token the revocation gate would refuse.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, Request

from api import secrets_audit
from api.envelope_secrets_delete_20640_test import _SECRET, _Coordinator, _run, store  # noqa: F401 -- fixture

_USER_TOKEN_ID = "user-42"  # the user the test's request authenticates as (``_client``'s auth stub)


def test_a_service_route_delete_records_the_service_principal_as_the_actor(store) -> None:  # noqa: F811
    """AC1: ``slm-backend`` is the actor of every record of the delete; the rider user token is not."""
    response, _ = _run(_Coordinator(), "/api/v2/secrets/system/" + _SECRET, store)

    assert response.status_code == 204
    assert store.events and {e.actor_id for e in store.events} == {"slm-backend"}
    assert _USER_TOKEN_ID not in {e.actor_id for e in store.events}


def _request() -> Request:
    return Request({"type": "http", "headers": [], "method": "DELETE", "path": "/"})


def _auth(user: dict) -> MagicMock:
    auth = MagicMock()
    auth.get_user_from_request.return_value = user
    return auth


@pytest.mark.asyncio
async def test_the_fallback_actor_is_none_for_a_token_the_revocation_gate_refuses() -> None:
    """AC2: a revoked token (password changed after it was minted) is no actor."""
    user = {"user_id": "u-revoked", "auth_method": "jwt"}
    refuse = AsyncMock(side_effect=HTTPException(status_code=401))
    with (
        patch("api.secrets_audit.get_auth_middleware", return_value=_auth(user)),
        patch("auth_revocation.reject_if_revoked_by_password_change", refuse),
    ):
        assert await secrets_audit._actor(_request()) is None
    refuse.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_fallback_actor_is_the_user_when_the_gate_passes() -> None:
    user = {"user_id": "u-ok", "auth_method": "jwt"}
    with (
        patch("api.secrets_audit.get_auth_middleware", return_value=_auth(user)),
        patch("auth_revocation.reject_if_revoked_by_password_change", AsyncMock()),
    ):
        assert await secrets_audit._actor(_request()) == "u-ok"
