# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both path pairs of a person's voice bundle answer from one read and one write (#20976)."""

from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.voice_bundle_admin import bundle_admin_router
from api.voice_bundle_user import router as user_router
from auth_middleware import get_current_user
from testkit.canonical_gate import real_admin_gate

_ADMIN = {"user_id": "boss", "username": "boss", "role": "admin"}
_ALICE = {"user_id": "alice", "username": "alice", "role": "user"}
_PAIRS = ("/api/voice/users/{}/bundle", "/api/admin/voice/bundle/{}")


class _Table:
    """``user_voice_bundle`` as the shared statements see it; ``broken`` makes every statement fail."""

    def __init__(self) -> None:
        self.rows: dict[str, str] = {}
        self.broken = False

    async def execute(self, statement, params):
        if self.broken:
            raise ConnectionError("database down")
        sql, uid = str(statement), params["uid"]
        if sql.lstrip().startswith("INSERT"):
            self.rows[uid] = params["bundle"]
        elif sql.lstrip().startswith("DELETE"):
            self.rows.pop(uid, None)
        result = MagicMock()
        result.fetchone.return_value = (self.rows[uid],) if uid in self.rows else None
        return result

    async def commit(self) -> None:
        return None


@pytest.fixture
def table():
    store = _Table()

    @asynccontextmanager
    async def _session():
        yield store

    with patch("user_management.database.db_session_context", _session):
        yield store


@pytest.fixture
def call():
    """``call(user, method, url, **kwargs)`` through the real admin gate."""
    resolver = MagicMock()
    current: dict = {}
    resolver.get_user_from_request.side_effect = lambda request: current["user"]
    app = FastAPI()
    app.include_router(user_router, prefix="/api/voice")
    app.include_router(bundle_admin_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    with real_admin_gate(resolver) as wire:
        client = wire(TestClient(app, raise_server_exceptions=False))

        def _call(user, method, url, **kwargs):
            current["user"] = user
            return client.request(method, url, **kwargs)

        yield _call


@pytest.mark.parametrize("writer", _PAIRS)
@pytest.mark.parametrize("bundle", ["voice_extended", None])
def test_both_paths_give_equal_answers(table, call, writer, bundle):
    table.rows["bob"] = "voice_admin"
    with patch("api.voice_bundle_user.emit"), patch("api.voice_bundle_admin.emit_compliance"):
        written = call(_ADMIN, "PUT", writer.format("bob"), json={"bundle_name": bundle})
    expected = {"user_id": "bob", "bundle_name": bundle}
    assert written.json() == expected, written.text
    assert [call(_ADMIN, "GET", pair.format("bob")).json() for pair in _PAIRS] == [expected, expected]


def test_an_ordinary_user_reads_their_own_and_nothing_else(table, call):
    table.rows["alice"] = "voice_safe"
    own, admin_form = (pair.format("alice") for pair in _PAIRS)
    assert call(_ALICE, "GET", own).json()["bundle_name"] == "voice_safe"
    assert call(_ALICE, "GET", admin_form).status_code == 403
    assert call(_ALICE, "GET", _PAIRS[0].format("bob")).status_code == 403
    for pair in _PAIRS:
        refused = call(_ALICE, "PUT", pair.format("alice"), json={"bundle_name": "voice_admin"})
        assert refused.status_code == 403
    assert table.rows == {"alice": "voice_safe"}


def test_a_failed_write_is_audited_on_the_voice_path(table, call):
    table.broken = True
    with patch("api.voice_bundle_user.emit") as audit:
        response = call(_ADMIN, "PUT", _PAIRS[0].format("bob"), json={"bundle_name": "voice_safe"})
    assert response.status_code == 500
    assert audit.call_args.args[0].outcome == "failure"


def test_a_failed_write_on_the_admin_path_records_no_success(table, call):
    table.broken = True
    with patch("api.voice_bundle_admin.emit_compliance") as audit:
        response = call(_ADMIN, "PUT", _PAIRS[1].format("bob"), json={"bundle_name": "voice_safe"})
    assert response.status_code == 500
    audit.assert_not_called()
