# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""User provider credentials write one audit event per set, rotate and delete, never the value (#22627)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import user_provider_credentials as routes
from autobot_shared.fake_credentials import openai_api_key

_KEY = openai_api_key(body="USER-PROVIDER-VALUE-22627")
_USER = uuid.uuid4()
_NAME = "provider_credential_openai"


def _db(existing=None) -> MagicMock:
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=existing)))
    db.commit = AsyncMock()

    async def refresh(row) -> None:  # the database assigns these on insert
        row.id, row.created_at, row.updated_at = uuid.uuid4(), datetime.now(timezone.utc), datetime.now(timezone.utc)

    db.refresh = AsyncMock(side_effect=refresh)
    return db


@pytest.fixture
def emitted():
    log = AsyncMock(return_value=True)
    with (
        patch("api.secrets_audit.audit_log", log),
        patch("api.secrets_audit.get_client_ip", return_value="203.0.113.9"),
        patch.object(routes, "SecretsService", return_value=MagicMock(cipher=MagicMock(encrypt=lambda b: b"sealed"))),
    ):
        yield log


def _assert_one_clean_event(log: AsyncMock, action: str) -> None:
    assert log.await_count == 1
    args, kwargs = log.await_args
    assert args[0] == action
    assert kwargs["user_id"] == str(_USER) and kwargs["details"]["name"] == _NAME
    assert _KEY not in repr(log.await_args)


@pytest.mark.asyncio
async def test_first_save_emits_one_create_event(emitted):
    body = routes.ProviderCredentialCreate(provider_name="openai", api_key=_KEY)
    await routes.create_or_update_credential(body, MagicMock(state=SimpleNamespace()), _USER, _db())
    _assert_one_clean_event(emitted, "secret.create")


@pytest.mark.asyncio
async def test_saving_again_records_the_attempt_before_replacing_then_the_outcome(emitted):
    existing = SimpleNamespace(
        id=uuid.uuid4(),
        encrypted_value="old",
        type="api_key",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    seen_at_attempt: list[str] = []
    calls: list[tuple[str, str]] = []

    async def record(operation, secret_id, request, result="success", **kwargs):
        calls.append((operation, result))
        if result == "attempted":
            seen_at_attempt.append(existing.encrypted_value)

    body = routes.ProviderCredentialCreate(provider_name="openai", api_key=_KEY)
    with patch.object(routes, "audit_secret_op", record):
        await routes.create_or_update_credential(body, MagicMock(state=SimpleNamespace()), _USER, _db(existing))
    assert calls == [("UPDATE", "attempted"), ("UPDATE", "success")]
    assert seen_at_attempt == ["old"]  # the attempt is on record while the old credential is still in place
    assert existing.encrypted_value == "sealed"


@pytest.mark.asyncio
async def test_an_unrecordable_attempt_leaves_the_existing_credential_untouched(emitted):
    existing = SimpleNamespace(id=uuid.uuid4(), encrypted_value="old", type="api_key")
    db = _db(existing)
    body = routes.ProviderCredentialCreate(provider_name="openai", api_key=_KEY)
    with patch.object(routes, "audit_secret_op", AsyncMock(side_effect=RuntimeError("audit down"))):
        with pytest.raises(Exception):
            await routes.create_or_update_credential(body, MagicMock(state=SimpleNamespace()), _USER, db)
    assert existing.encrypted_value == "old"
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_emits_one_delete_event(emitted):
    row = SimpleNamespace(id=uuid.uuid4(), deactivate=MagicMock())
    with patch("api.secrets_audit._record_attempt", AsyncMock()):  # the attempt's own store is covered below
        await routes.delete_credential("openai", MagicMock(state=SimpleNamespace()), _USER, _db(row))
    row.deactivate.assert_called_once()
    _assert_one_clean_event(emitted, "secret.delete")


@pytest.mark.asyncio
async def test_delete_records_the_attempt_before_deactivating_then_the_outcome(emitted):
    """#22992: the required ``attempted`` record is on file while the credential is still active."""
    row = SimpleNamespace(id=uuid.uuid4(), active=True)
    row.deactivate = lambda: setattr(row, "active", False)
    calls: list[tuple[str, str, bool]] = []

    async def record(operation, secret_id, request, result="success", **kwargs):
        calls.append((operation, result, row.active))

    with patch.object(routes, "audit_secret_op", record):
        await routes.delete_credential("openai", MagicMock(state=SimpleNamespace()), _USER, _db(row))
    assert calls == [("DELETE", "attempted", True), ("DELETE", "success", False)]


@pytest.mark.asyncio
async def test_an_unrecordable_delete_attempt_leaves_the_credential_active(emitted):
    row = SimpleNamespace(id=uuid.uuid4(), deactivate=MagicMock())
    db = _db(row)
    with patch.object(routes, "audit_secret_op", AsyncMock(side_effect=RuntimeError("audit down"))):
        with pytest.raises(Exception):
            await routes.delete_credential("openai", MagicMock(state=SimpleNamespace()), _USER, db)
    row.deactivate.assert_not_called()
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_delete_leaves_the_attempt_and_records_the_failure_from_the_saved_id(emitted):
    """A commit that fails leaves the ``attempted`` record, then ``failed``; the expired row is never read again."""
    saved = uuid.uuid4()

    class Expiring(SimpleNamespace):
        reads = 0

        @property
        def id(self):
            Expiring.reads += 1
            if Expiring.reads > 1:
                raise RuntimeError("PendingRollbackError")
            return saved

    row = Expiring(deactivate=MagicMock())
    db = _db(row)
    db.commit = AsyncMock(side_effect=ValueError("flush failed"))
    calls: list[tuple[str, str, str]] = []

    async def record(operation, secret_id, request, result="success", **kwargs):
        calls.append((operation, secret_id, result))

    # the route's error boundary turns the commit failure into an API error; the audit trail is what is asserted
    with patch.object(routes, "audit_secret_op", record), pytest.raises(HTTPException):
        await routes.delete_credential("openai", MagicMock(state=SimpleNamespace()), _USER, db)
    assert calls == [("DELETE", str(saved), "attempted"), ("DELETE", str(saved), "failed")]


@pytest.mark.asyncio
async def test_a_failed_response_refresh_still_leaves_the_committed_create_on_record(emitted):
    """The commit succeeded, so the CREATE is recorded before the refresh that can fail (#22641)."""
    db = _db()
    db.refresh = AsyncMock(side_effect=RuntimeError("refresh failed"))
    body = routes.ProviderCredentialCreate(provider_name="openai", api_key=_KEY)
    with pytest.raises(Exception):
        await routes.create_or_update_credential(body, MagicMock(state=SimpleNamespace()), _USER, db)
    _assert_one_clean_event(emitted, "secret.create")


@pytest.mark.asyncio
async def test_a_failed_rotation_records_its_outcome_from_the_saved_id(emitted):
    """A failed commit expires the row: the handler uses the id saved before the write, never the row (#22641)."""
    saved = uuid.uuid4()

    class Expiring(SimpleNamespace):
        reads = 0

        @property
        def id(self):
            Expiring.reads += 1
            if Expiring.reads > 1:  # only the first read (before the write) works; later ones would raise
                raise RuntimeError("PendingRollbackError")
            return saved

    existing = Expiring(encrypted_value="old", type="api_key")
    db = _db(existing)
    db.commit = AsyncMock(side_effect=ValueError("flush failed"))
    calls: list[tuple[str, str, str]] = []

    async def record(operation, secret_id, request, result="success", **kwargs):
        calls.append((operation, secret_id, result))

    body = routes.ProviderCredentialCreate(provider_name="openai", api_key=_KEY)
    with patch.object(routes, "audit_secret_op", record), pytest.raises(Exception):
        await routes.create_or_update_credential(body, MagicMock(state=SimpleNamespace()), _USER, db)
    assert calls == [("UPDATE", str(saved), "attempted"), ("UPDATE", str(saved), "failed")]
