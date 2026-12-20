# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23307: the Slack account picker lists the caller's own secrets only, by id and name, never a value."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.session_remote_approval as route
from auth_middleware import get_current_user

URL = "/api/chat/remote-approval/accounts"
ME = {"user_id": "me", "username": "alice"}


def _slack(n: int) -> str:
    return f"connector:slack:7c0f2f0e-0000-4000-8000-00000000000{n}:auth"


ROWS = [
    {"id": "s1", "name": _slack(1), "created_by": "me", "created_at": "2026-12-19T10:00:00", "encrypted_value": "x"},
    {"id": "s2", "name": _slack(2), "created_by": "other"},
    {"id": "s3", "name": _slack(3), "created_by": None},
    {"id": "s4", "name": _slack(4), "created_by": "me", "value": "hunter2"},
    {"id": "s5", "name": "connector:github:7c0f2f0e-0000-4000-8000-000000000005:auth", "created_by": "me"},
    {"id": "s6", "name": "my own api key", "created_by": "me"},
]


def _client(user):
    app = FastAPI()
    app.include_router(route.router, prefix="/api")

    async def _user():
        if user is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return user

    app.dependency_overrides[get_current_user] = _user
    return TestClient(app)


@pytest.fixture
def store():
    service = MagicMock(list_secrets=MagicMock(return_value=ROWS))
    with patch.object(route, "get_secrets_service", return_value=service):
        yield service


def test_only_the_callers_own_slack_entries_are_listed_by_id_name_and_date(store):
    body = _client(ME).get(URL).json()["data"]["accounts"]
    assert body == [
        {"id": "s1", "name": _slack(1), "created_at": "2026-12-19T10:00:00"},
        {"id": "s4", "name": _slack(4), "created_at": None},
    ]


def test_no_value_or_other_field_is_ever_in_the_response(store):
    text = _client(ME).get(URL).text
    assert "hunter2" not in text and "encrypted" not in text and '"s2"' not in text and '"s3"' not in text


def test_the_listing_is_a_metadata_read_without_values(store):
    _client(ME).get(URL)
    store.get_secret.assert_not_called()


def test_an_unauthenticated_caller_is_refused(store):
    assert _client(None).get(URL).status_code == 401
    store.list_secrets.assert_not_called()


@pytest.mark.parametrize("user", [{"user_id": "admin", "auth_disabled": True}, {"username": "no-id"}])
def test_a_synthetic_or_unidentifiable_caller_is_refused(store, user):
    assert _client(user).get(URL).status_code == 403
    store.list_secrets.assert_not_called()
