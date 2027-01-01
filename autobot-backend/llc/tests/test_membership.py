# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for LLC company membership service (GH#8223).

Verifies:
  1. add_member inserts a new membership row.
  2. add_member raises MemberAlreadyExistsError when duplicate.
  3. remove_member deletes the membership row.
  4. remove_member raises MemberNotFoundError when absent.
  5. list_members returns all members for the given company.
  6. is_member returns True/False correctly.
  7. (#19987) membership changes log membership.* event types; add_member tells
     a unique violation (409) from a foreign-key violation (404).
"""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from llc.api import company_members as routes
from llc.models.enums import ActivityEventType, MembershipRole
from llc.models.membership import LLCCompanyMembership
from llc.services.activity_log import LLCActivityLogService
from llc.services.membership_service import (
    MemberAlreadyExistsError,
    MemberNotFoundError,
    MembershipService,
)
from llc.services.project_scope import ProjectGrantService


def _make_membership(company_id=None, user_id=None, role=MembershipRole.MEMBER) -> MagicMock:
    m = MagicMock(spec=LLCCompanyMembership)
    m.id = uuid.uuid4()
    m.company_id = uuid.UUID(company_id) if company_id else uuid.uuid4()
    m.user_id = uuid.UUID(user_id) if user_id else uuid.uuid4()
    m.role = role
    return m


@pytest.fixture
def service():
    return MembershipService(activity_log=AsyncMock(spec=LLCActivityLogService))


@pytest.fixture
def mock_session():
    session = AsyncMock()
    session.flush = AsyncMock()
    session.add = MagicMock()
    result = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session._result = result
    return session


class TestAddMember:
    async def test_add_member_inserts_row(self, service, mock_session):
        company_id = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        mock_session._result.scalar_one_or_none.return_value = None  # no existing

        await service.add_member(mock_session, company_id, user_id, MembershipRole.ADMIN)

        mock_session.add.assert_called_once()
        added = mock_session.add.call_args[0][0]
        assert str(added.company_id) == company_id
        assert str(added.user_id) == user_id
        assert added.role == MembershipRole.ADMIN
        mock_session.flush.assert_called_once()

    async def test_add_member_duplicate_raises(self, service, mock_session):
        company_id = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        existing = _make_membership(company_id=company_id, user_id=user_id)
        mock_session._result.scalar_one_or_none.return_value = existing

        with pytest.raises(MemberAlreadyExistsError):
            await service.add_member(mock_session, company_id, user_id)


class TestRemoveMember:
    async def test_remove_member_deletes_row(self, service, mock_session):
        company_id = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        existing = _make_membership(company_id=company_id, user_id=user_id)
        mock_session._result.scalar_one_or_none.return_value = existing

        with patch.object(ProjectGrantService, "end_all_of", AsyncMock()) as end_grants:
            await service.remove_member(mock_session, company_id, user_id)

        end_grants.assert_awaited_once()
        # execute called twice: get_member + delete
        assert mock_session.execute.await_count == 2
        mock_session.flush.assert_called_once()

    async def test_remove_nonexistent_raises(self, service, mock_session):
        mock_session._result.scalar_one_or_none.return_value = None

        with pytest.raises(MemberNotFoundError):
            await service.remove_member(mock_session, str(uuid.uuid4()), str(uuid.uuid4()))


class TestListMembers:
    async def test_list_members_returns_all(self, service, mock_session):
        company_id = str(uuid.uuid4())
        members = [_make_membership(company_id=company_id) for _ in range(3)]
        mock_session._result.scalars.return_value.all.return_value = members

        result = await service.list_members(mock_session, company_id)

        assert len(result) == 3


class TestIsMember:
    async def test_is_member_true(self, service, mock_session):
        existing = _make_membership()
        mock_session._result.scalar_one_or_none.return_value = existing
        assert await service.is_member(mock_session, str(uuid.uuid4()), str(uuid.uuid4())) is True

    async def test_is_member_false(self, service, mock_session):
        mock_session._result.scalar_one_or_none.return_value = None
        assert await service.is_member(mock_session, str(uuid.uuid4()), str(uuid.uuid4())) is False


# --- #19987: membership event types and add_member integrity errors ---

_COMPANY = uuid.uuid4()
_ACTOR = uuid.uuid4()
_TARGET = uuid.uuid4()


class _PgError(Exception):
    """A driver error as asyncpg/psycopg raise it: the SQLSTATE rides on the wrapped exception."""

    def __init__(self, sqlstate: str, message: str):
        super().__init__(message)
        self.sqlstate = sqlstate


def _integrity(sqlstate: str, message: str) -> IntegrityError:
    return IntegrityError("INSERT INTO llc_company_memberships", {}, _PgError(sqlstate, message))


_UNIQUE = _integrity(
    "23505",
    'duplicate key value violates unique constraint "uq_llc_company_memberships"',
)
_FOREIGN_KEY = _integrity(
    "23503",
    'insert violates foreign key constraint "llc_company_memberships_company_id_fkey"',
)


def _service():
    log = MagicMock(record=AsyncMock())
    return MembershipService(activity_log=log), log


def _member(role=MembershipRole.MEMBER):
    return MagicMock(id=uuid.uuid4(), role=role)


@pytest.mark.asyncio
async def test_add_is_logged_as_membership_added_with_actor_and_after():
    svc, log = _service()
    with patch.object(svc, "get_member", AsyncMock(return_value=None)):
        await svc.add_member(AsyncMock(), str(_COMPANY), str(_TARGET), MembershipRole.ADMIN, actor_id=str(_ACTOR))
    kwargs = log.record.await_args.kwargs
    assert kwargs["event_type"] is ActivityEventType.MEMBERSHIP_ADDED
    assert kwargs["actor_id"] == str(_ACTOR)
    assert kwargs["after"] == {"user_id": str(_TARGET), "role": "admin"}


@pytest.mark.asyncio
async def test_role_change_is_logged_as_membership_role_changed_with_before_and_after():
    svc, log = _service()
    with patch.object(svc, "get_member", AsyncMock(return_value=_member())):
        await svc.change_role(AsyncMock(), str(_COMPANY), str(_TARGET), MembershipRole.ADMIN, actor_id=str(_ACTOR))
    kwargs = log.record.await_args.kwargs
    assert kwargs["event_type"] is ActivityEventType.MEMBERSHIP_ROLE_CHANGED
    assert kwargs["actor_id"] == str(_ACTOR)
    assert kwargs["before"]["role"] == "member"
    assert kwargs["after"]["role"] == "admin"


@pytest.mark.asyncio
async def test_remove_is_logged_as_membership_removed_with_actor_and_before():
    svc, log = _service()
    with (
        patch.object(svc, "get_member", AsyncMock(return_value=_member())),
        patch.object(ProjectGrantService, "end_all_of", AsyncMock()),
    ):
        await svc.remove_member(AsyncMock(), str(_COMPANY), str(_TARGET), actor_id=str(_ACTOR))
    kwargs = log.record.await_args.kwargs
    assert kwargs["event_type"] is ActivityEventType.MEMBERSHIP_REMOVED
    assert kwargs["actor_id"] == str(_ACTOR)
    assert kwargs["before"] == {"user_id": str(_TARGET), "role": "member"}


def test_the_three_membership_event_types_are_distinct_and_not_agent_events():
    types = {
        ActivityEventType.MEMBERSHIP_ADDED,
        ActivityEventType.MEMBERSHIP_ROLE_CHANGED,
        ActivityEventType.MEMBERSHIP_REMOVED,
    }
    assert len(types) == 3
    assert not types & {
        ActivityEventType.AGENT_ASSIGNED,
        ActivityEventType.AGENT_UNASSIGNED,
    }


async def _add_failing_with(error: IntegrityError) -> HTTPException:
    svc = MagicMock(add_member=AsyncMock(side_effect=error))
    session = AsyncMock()
    ctx = MagicMock(org_id=_COMPANY, user_id=_ACTOR, is_platform_admin=True)
    body = routes.MemberAddRequest(user_id=_TARGET, role=MembershipRole.MEMBER)
    with (
        patch.object(routes, "lock_company_members", AsyncMock()),
        patch.object(routes, "authorize_member_change", AsyncMock()),
        pytest.raises(HTTPException) as raised,
    ):
        await routes.add_member(_COMPANY, body, session, svc, {}, ctx)
    session.rollback.assert_awaited_once()
    return raised.value


@pytest.mark.asyncio
async def test_a_unique_violation_on_add_is_409():
    refused = await _add_failing_with(_UNIQUE)
    assert refused.status_code == 409
    assert "constraint" not in str(refused.detail)


@pytest.mark.asyncio
async def test_a_foreign_key_violation_on_add_is_404():
    refused = await _add_failing_with(_FOREIGN_KEY)
    assert refused.status_code == 404


@pytest.mark.asyncio
async def test_the_two_integrity_errors_are_not_answered_alike():
    unique = await _add_failing_with(_UNIQUE)
    foreign_key = await _add_failing_with(_FOREIGN_KEY)
    assert unique.status_code != foreign_key.status_code
    assert unique.detail != foreign_key.detail


@pytest.mark.asyncio
async def test_sqlite_message_text_is_told_apart_too():
    """CI runs SQLite, which has no SQLSTATE: the message prefix has to carry the same distinction."""
    unique = await _add_failing_with(IntegrityError("i", {}, Exception("UNIQUE constraint failed: m.company_id")))
    foreign_key = await _add_failing_with(IntegrityError("i", {}, Exception("FOREIGN KEY constraint failed")))
    assert (unique.status_code, foreign_key.status_code) == (409, 404)
