# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Membership changes carry their own event types, and an add's integrity errors are told apart (#19987)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from llc.api import company_members as routes
from llc.models.enums import ActivityEventType, MembershipRole as Role
from llc.services.membership_service import MembershipService

_COMPANY = uuid.uuid4()
_ACTOR = uuid.uuid4()
_TARGET = uuid.uuid4()


class _PgError(Exception):
    """A driver error as asyncpg/psycopg raise it: the SQLSTATE rides on the wrapped exception."""

    def __init__(self, sqlstate: str, message: str):
        super().__init__(message)
        self.sqlstate = sqlstate


def _integrity(sqlstate: str, message: str) -> IntegrityError:
    return IntegrityError(
        "INSERT INTO llc_company_memberships", {}, _PgError(sqlstate, message)
    )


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


def _member(role=Role.MEMBER):
    return MagicMock(id=uuid.uuid4(), role=role)


@pytest.mark.asyncio
async def test_add_is_logged_as_membership_added_with_actor_and_after():
    svc, log = _service()
    with patch.object(svc, "get_member", AsyncMock(return_value=None)):
        await svc.add_member(
            AsyncMock(), str(_COMPANY), str(_TARGET), Role.ADMIN, actor_id=str(_ACTOR)
        )
    kwargs = log.record.await_args.kwargs
    assert kwargs["event_type"] is ActivityEventType.MEMBERSHIP_ADDED
    assert kwargs["actor_id"] == str(_ACTOR)
    assert kwargs["after"] == {"user_id": str(_TARGET), "role": "admin"}


@pytest.mark.asyncio
async def test_role_change_is_logged_as_membership_role_changed_with_before_and_after():
    svc, log = _service()
    with patch.object(svc, "get_member", AsyncMock(return_value=_member())):
        await svc.change_role(
            AsyncMock(), str(_COMPANY), str(_TARGET), Role.ADMIN, actor_id=str(_ACTOR)
        )
    kwargs = log.record.await_args.kwargs
    assert kwargs["event_type"] is ActivityEventType.MEMBERSHIP_ROLE_CHANGED
    assert kwargs["actor_id"] == str(_ACTOR)
    assert kwargs["before"]["role"] == "member"
    assert kwargs["after"]["role"] == "admin"


@pytest.mark.asyncio
async def test_remove_is_logged_as_membership_removed_with_actor_and_before():
    svc, log = _service()
    with patch.object(svc, "get_member", AsyncMock(return_value=_member())):
        await svc.remove_member(
            AsyncMock(), str(_COMPANY), str(_TARGET), actor_id=str(_ACTOR)
        )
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
    body = routes.MemberAddRequest(user_id=_TARGET, role=Role.MEMBER)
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
    unique = await _add_failing_with(
        IntegrityError("i", {}, Exception("UNIQUE constraint failed: m.company_id"))
    )
    foreign_key = await _add_failing_with(
        IntegrityError("i", {}, Exception("FOREIGN KEY constraint failed"))
    )
    assert (unique.status_code, foreign_key.status_code) == (409, 404)
