# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A captured provider key is served only after its vault write commits (#23169 review).

``capture_provider_key`` used to publish into the process cache before the caller's commit, so a
rolled-back write kept resolving. Callers now commit, then publish.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import services.provider_key_vault as vault
from services import provider_key_migration_action as action
from testkit.fake_async_session import FakeAsyncSession

_NAME = "GEMINI_API_KEY"
_FAKE = "obviously-fake-value"  # pragma: allowlist secret


class _FailingCommit(FakeAsyncSession):
    async def commit(self) -> None:
        raise RuntimeError("commit failed")


def _factory(session):
    return MagicMock(return_value=session)


@pytest.mark.asyncio
async def test_capture_itself_does_not_publish():
    vault._hydrated_keys.pop(_NAME, None)
    with (
        patch.object(vault, "_find_system_secret_id", AsyncMock(return_value=None)),
        patch("services.envelope_secrets_service.EnvelopeSecretsService", return_value=MagicMock(create=AsyncMock())),
    ):
        assert await vault.capture_provider_key(MagicMock(), name=_NAME, plaintext=_FAKE, created_by=None)
    assert _NAME not in vault._hydrated_keys


@pytest.mark.asyncio
@pytest.mark.parametrize("session_cls, served", [(FakeAsyncSession, True), (_FailingCommit, False)])
async def test_the_mirror_publishes_only_after_a_successful_commit(session_cls, served):
    with (
        patch.object(vault, "capture_provider_key", AsyncMock(return_value=True)),
        patch("user_management.database.get_async_session_factory", return_value=_factory(session_cls())),
    ):
        assert await vault.mirror_provider_key_best_effort(_NAME, _FAKE, uuid.uuid4()) is served
    assert (vault._hydrated_keys.get(_NAME) == _FAKE) is served


@pytest.mark.asyncio
@pytest.mark.parametrize("session_cls, outcome", [(FakeAsyncSession, "migrated"), (_FailingCommit, "failed")])
async def test_the_migration_publishes_only_after_a_successful_commit(session_cls, outcome, monkeypatch):
    monkeypatch.setenv(_NAME, _FAKE)
    monkeypatch.setattr(action, "capture_provider_key", AsyncMock(return_value=True))
    assert await action._migrate_one(session_cls(), _NAME, uuid.uuid4()) == outcome
    assert (vault._hydrated_keys.get(_NAME) == _FAKE) is (outcome == "migrated")
