# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may clear a session's checkpoints, and what the route answers (#1482)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.chat_sessions as chat_sessions
import security.session_posture as session_posture
from security.session_owner_errors import SessionOwnerUnreadable

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"
OTHER_SID = "0b9e8d7c-6a5b-4c3d-8e2f-1a0b9c8d7e6f"
ORG = "11111111-1111-4111-8111-111111111111"
OTHER_ORG = "22222222-2222-4222-8222-222222222222"


def _user(role: str, org: str | None = ORG, **extra) -> dict:
    return {"username": "u", "role": role, "org_id": org, **extra}


@pytest.fixture
def clear(monkeypatch):
    """DELETE the checkpoints as *user*; *recorded*, *company* and *damaged* describe ``SID`` only."""
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr("chat_workflow.graph.delete_thread_checkpoints", delete)
    manager = MagicMock(get_session_company=AsyncMock(return_value=None))
    monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda _r: manager)

    def _call(
        user, recorded: str | None = ORG, session_id: str = SID, company: str | None = None, damaged=False, store=None
    ):
        async def _context(key):
            return {"org_id": recorded} if recorded and key.endswith(SID) else {}

        async def _company(asked):
            if damaged and asked == SID:
                raise SessionOwnerUnreadable("unreadable")
            return company if asked == SID else None

        manager.get_session_company.side_effect = _company
        redis = MagicMock(hgetall=_context)
        factory = store or AsyncMock(return_value=redis)
        monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", factory)
        monkeypatch.setattr(session_posture, "resolve_human_user", AsyncMock(return_value=user))
        app = FastAPI()
        app.include_router(chat_sessions.router, prefix="/api")
        client = TestClient(app, raise_server_exceptions=False)
        return client.delete(f"/api/sessions/{session_id}/checkpoints")

    _call.delete = delete
    return _call


@pytest.mark.parametrize(
    "user,recorded",
    [
        (_user("org_admin"), ORG),
        (_user("admin"), OTHER_ORG),
        (_user("admin", org=None), None),
        (_user("superadmin"), OTHER_ORG),
        (_user("admin", org=None, auth_disabled=True), None),
    ],
    ids=["org_admin-own-org", "admin-other-org", "admin-no-record", "superadmin", "login-off"],
)
def test_allowed_callers_clear_the_checkpoints(clear, user, recorded):
    assert clear(user, recorded=recorded).status_code == 200
    clear.delete.assert_awaited_once_with(SID)


@pytest.mark.parametrize(
    "user,recorded",
    [
        (_user("org_admin"), OTHER_ORG),
        (_user("org_admin"), None),
        (_user("org_admin", org=None), ORG),
        (_user("user"), ORG),
        (_user("operator"), ORG),
    ],
    ids=["org_admin-other-org", "org_admin-no-record", "org_admin-no-org", "user", "operator"],
)
def test_a_refused_call_deletes_nothing(clear, user, recorded):
    assert clear(user, recorded=recorded).status_code == 403
    clear.delete.assert_not_awaited()


def test_an_anonymous_call_is_401_and_deletes_nothing(clear):
    assert clear(None).status_code == 401
    clear.delete.assert_not_awaited()


@pytest.mark.parametrize("role", ["user", "org_admin"])
def test_the_refusal_does_not_depend_on_the_session_existing(clear, role):
    recorded = clear(_user(role), recorded=OTHER_ORG)
    unknown = clear(_user(role), recorded=OTHER_ORG, session_id=OTHER_SID)
    assert (recorded.status_code, recorded.json()) == (unknown.status_code, unknown.json())


@pytest.mark.parametrize("state", [{"damaged": True}, {"company": OTHER_ORG}], ids=["damaged-chat", "other-company"])
@pytest.mark.parametrize("role", ["admin", "superadmin"])
def test_a_platform_admin_recovers_any_chat(clear, role, state):
    assert clear(_user(role), **state).status_code == 200
    clear.delete.assert_awaited_once_with(SID)


@pytest.mark.parametrize("role", ["user", "org_admin"])
def test_a_damaged_chat_is_refused_like_an_unknown_one(clear, role):
    damaged = clear(_user(role), recorded=OTHER_ORG, damaged=True)
    unknown = clear(_user(role), recorded=OTHER_ORG, session_id=OTHER_SID)
    assert damaged.status_code == 403
    assert (damaged.status_code, damaged.json()) == (unknown.status_code, unknown.json())
    clear.delete.assert_not_awaited()


def test_an_org_admin_is_refused_a_chat_of_another_company(clear):
    assert clear(_user("org_admin"), company=OTHER_ORG).status_code == 403
    clear.delete.assert_not_awaited()


def test_an_unreachable_record_store_is_a_403(clear):
    failing = AsyncMock(side_effect=ConnectionError("down"))
    assert clear(_user("org_admin"), store=failing).status_code == 403
    clear.delete.assert_not_awaited()


def test_a_failed_deletion_is_not_reported_as_success(clear):
    clear.delete.return_value = False
    response = clear(_user("admin"))
    assert response.status_code == 500
    assert "CHECKPOINT_CLEAR_FAILED" in response.text
