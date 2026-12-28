# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for ApiKeyService (GH#8218)."""

import hashlib
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from llc.services.api_key import ApiKeyService, _hash_key


def _quiet_log() -> MagicMock:
    """An activity log that accepts every row: these tests drive a mocked session, not the audit table (#20101)."""
    return MagicMock(record=AsyncMock())


def _make_key_record(revoked: bool = False) -> MagicMock:
    record = MagicMock()
    record.id = uuid.uuid4()
    record.agent_id = "agent-001"
    record.company_id = "company-001"
    record.name = "test-key"
    record.revoked_at = datetime.now(timezone.utc) if revoked else None
    record.created_at = datetime.now(timezone.utc)
    return record


def _make_session(scalar=None) -> AsyncMock:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = scalar
    session.execute.return_value = result
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.mark.asyncio
async def test_issue_key_returns_plaintext() -> None:
    session = _make_session()
    svc = ApiKeyService(activity_log=_quiet_log())
    record, plaintext = await svc.issue_key(session, "agent-001", "co-001", "mykey")
    assert plaintext.startswith("llc_")
    assert len(plaintext) > 10


@pytest.mark.asyncio
async def test_issue_key_stores_hash() -> None:
    session = _make_session()
    svc = ApiKeyService(activity_log=_quiet_log())
    record, plaintext = await svc.issue_key(session, "agent-001", "co-001", "mykey")
    session.add.assert_called_once()
    added = session.add.call_args[0][0]
    assert added.key_hash == hashlib.sha256(plaintext.encode()).hexdigest()


@pytest.mark.asyncio
async def test_revoke_key_not_found_raises() -> None:
    session = _make_session(scalar=None)
    svc = ApiKeyService(activity_log=_quiet_log())
    with pytest.raises(KeyError):
        await svc.revoke_key(session, "agent-001", uuid.uuid4(), company_id="co-001")


@pytest.mark.asyncio
async def test_validate_key_valid() -> None:
    record = _make_key_record()
    session = _make_session(scalar=record)
    svc = ApiKeyService(activity_log=_quiet_log())
    result = await svc.validate_key(session, "llc_sometoken")
    assert result is record


@pytest.mark.asyncio
async def test_validate_key_revoked_returns_none() -> None:
    session = _make_session(scalar=None)  # DB returns None for revoked key
    svc = ApiKeyService(activity_log=_quiet_log())
    result = await svc.validate_key(session, "llc_sometoken")
    assert result is None


def test_hash_key_deterministic() -> None:
    h1 = _hash_key("llc_test")
    h2 = _hash_key("llc_test")
    assert h1 == h2


def test_hash_key_different_for_different_keys() -> None:
    assert _hash_key("llc_a") != _hash_key("llc_b")


@pytest.mark.asyncio
async def test_issue_key_sets_expires_at() -> None:
    # GH#9623: ephemeral run-scoped keys carry a TTL backstop.
    session = _make_session()
    svc = ApiKeyService(activity_log=_quiet_log())
    exp = datetime(2030, 1, 1, tzinfo=timezone.utc)
    await svc.issue_key(session, "agent-001", "co-001", "ephemeral", expires_at=exp)
    added = session.add.call_args[0][0]
    assert added.expires_at == exp


@pytest.mark.asyncio
async def test_issue_key_defaults_no_expiry() -> None:
    # GH#9623: long-lived keys still default to no expiry (NULL).
    session = _make_session()
    svc = ApiKeyService(activity_log=_quiet_log())
    await svc.issue_key(session, "agent-001", "co-001", "longlived")
    added = session.add.call_args[0][0]
    assert added.expires_at is None


def _failing_log() -> MagicMock:
    """An activity log whose every write faults, to prove a path does not depend on it (#20101)."""
    return MagicMock(record=AsyncMock(side_effect=RuntimeError("activity log down")))


@pytest.mark.asyncio
async def test_unaudited_issue_writes_no_activity_row() -> None:
    session = _make_session()
    log = _failing_log()
    await ApiKeyService(activity_log=log).issue_key(session, "agent-001", "co-001", "run-key", audited=False)
    log.record.assert_not_awaited()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_unaudited_revoke_commits_despite_failing_activity_log() -> None:
    record = _make_key_record()
    session = _make_session(scalar=record)
    log = _failing_log()
    await ApiKeyService(activity_log=log).revoke_key(
        session, "agent-001", record.id, audited=False, company_id="company-001"
    )
    log.record.assert_not_awaited()
    assert record.revoked_at is not None
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_audited_revoke_still_fails_on_activity_log_fault() -> None:
    from llc.services.actor import ActivityRecordError

    record = _make_key_record()
    session = _make_session(scalar=record)
    with pytest.raises(ActivityRecordError):
        await ApiKeyService(activity_log=_failing_log()).revoke_key(
            session, "agent-001", record.id, actor_agent_id="agent-001", company_id="company-001"
        )
    session.commit.assert_not_awaited()
