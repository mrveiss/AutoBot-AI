# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One audit event per envelope-store write, with the key name, actor and operation and never the value (#22627).

Delete is recorded by ``audited_delete`` (see ``envelope_secrets_delete_20640_test``); these cover create and rotate
on the user route and on the service-identity System-vault route.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Response

from api import envelope_secrets as routes

_VALUE = "SUPER-SECRET-VALUE-22627"  # pragma: allowlist secret
_USER = uuid.uuid4()
_BODY = routes.CreateSecretBody(owner_vault="system", name="OPENAI_API_KEY", secret_type="api_key", value=_VALUE)
_ROTATE = routes.RotateBody(value=_VALUE)


def _secret(already_existed: bool = False) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        name="OPENAI_API_KEY",
        type="api_key",
        owner_vault="system",
        version=1,
        already_existed=already_existed,
    )


@pytest.fixture
def emitted():
    """Every record that reaches the canonical audit store, as ``(action, kwargs)``."""
    log = AsyncMock(return_value=True)
    with (
        patch("api.secrets_audit.audit_log", log),
        patch("api.secrets_audit.get_client_ip", return_value="203.0.113.9"),
        patch("api.secrets_audit._actor", return_value=None),
        patch.object(routes, "_require_system_vault", lambda vault, service_id: None),
    ):
        yield log


def _request() -> MagicMock:
    return MagicMock(state=SimpleNamespace())


def _assert_one_clean_event(log: AsyncMock, action: str, **expected) -> None:
    assert log.await_count == 1
    args, kwargs = log.await_args
    assert args[0] == action
    assert kwargs["details"]["name"] == "OPENAI_API_KEY"
    for key, value in expected.items():
        assert kwargs.get(key, kwargs["details"].get(key)) == value
    assert _VALUE not in repr(log.await_args)


@pytest.mark.asyncio
async def test_user_create_emits_one_event_with_the_actor(emitted):
    coordinator = MagicMock(create=AsyncMock(return_value=_secret()))
    await routes.create_secret(_BODY, _request(), Response(), (_USER, set()), AsyncMock(), coordinator)
    _assert_one_clean_event(emitted, "secret.create", user_id=str(_USER))


@pytest.mark.asyncio
async def test_service_create_emits_one_event_naming_the_service(emitted):
    coordinator = MagicMock(service_create=AsyncMock(return_value=_secret()))
    await routes.service_create_system_secret(_BODY, _request(), Response(), "svc-a", AsyncMock(), coordinator)
    _assert_one_clean_event(emitted, "secret.create", service="svc-a")


@pytest.mark.asyncio
async def test_an_idempotent_create_that_wrote_nothing_emits_nothing(emitted):
    coordinator = MagicMock(create=AsyncMock(return_value=_secret(already_existed=True)))
    await routes.create_secret(_BODY, _request(), Response(), (_USER, set()), AsyncMock(), coordinator)
    emitted.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_rotate_emits_one_event_with_the_actor(emitted):
    coordinator = MagicMock(rotate=AsyncMock(return_value=_secret()))
    await routes.rotate_secret(uuid.uuid4(), _ROTATE, _request(), (_USER, set()), AsyncMock(), coordinator)
    _assert_one_clean_event(emitted, "secret.update", user_id=str(_USER))


@pytest.mark.asyncio
async def test_service_rotate_emits_one_event_naming_the_service(emitted):
    coordinator = MagicMock(service_rotate=AsyncMock(return_value=_secret()))
    await routes.service_rotate_system_secret(uuid.uuid4(), _ROTATE, _request(), "svc-a", AsyncMock(), coordinator)
    _assert_one_clean_event(emitted, "secret.update", service="svc-a")


@pytest.mark.asyncio
async def test_a_refused_write_emits_no_success_event(emitted):
    from services.envelope_secrets_service import SecretNotFoundError

    coordinator = MagicMock(rotate=AsyncMock(side_effect=SecretNotFoundError("x")))
    with pytest.raises(Exception):
        await routes.rotate_secret(uuid.uuid4(), _ROTATE, _request(), (_USER, set()), AsyncMock(), coordinator)
    emitted.assert_not_awaited()
