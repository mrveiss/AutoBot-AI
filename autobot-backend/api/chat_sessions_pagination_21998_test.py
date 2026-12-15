# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An out-of-range page/per_page is a client error (4xx) naming the range, not a 500 (#21998)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.chat_sessions as chat_sessions
import api.chat_sessions_pagination as chat_sessions_pagination
from security.session_ownership import validate_session_ownership

SID = "6a1d0b6f-2c3d-4e4f-9a01-1b2c3d4e5f60"


@pytest.fixture
def client(monkeypatch):
    manager = MagicMock()
    manager.get_session_message_count = AsyncMock(return_value=0)
    monkeypatch.setattr(chat_sessions, "get_chat_history_manager", lambda _r: manager)
    monkeypatch.setattr(chat_sessions, "fetch_session_messages", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat_sessions, "log_request_context", MagicMock())
    app = FastAPI()
    app.include_router(chat_sessions.router, prefix="/api")
    app.dependency_overrides[validate_session_ownership] = lambda: {"valid": True}
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("query", ["per_page=200", "per_page=0", "page=0", "page=-1"])
def test_out_of_range_is_4xx_with_the_range_stated(client, query):
    response = client.get(f"/api/chat/sessions/{SID}?{query}")

    assert response.status_code == 400
    reason = response.json()["detail"]["error"]["details"]["reason"]
    assert reason == f"page must be >= 1 and per_page 1-{chat_sessions_pagination.CHAT_MAX_PER_PAGE}"
    assert "page must be >= 1" in reason
    assert f"1-{chat_sessions_pagination.CHAT_MAX_PER_PAGE}" in reason


def test_out_of_range_is_not_logged_as_a_server_fault(client, caplog):
    with caplog.at_level("WARNING"):
        client.get(f"/api/chat/sessions/{SID}?per_page=200")

    records = [r for r in caplog.records if "get_session_messages" in r.getMessage()]
    assert records
    assert all(r.levelname == "WARNING" for r in records)


@pytest.mark.parametrize("query", ["", "per_page=100", "page=2&per_page=1"])
def test_valid_request_is_200(client, query):
    assert client.get(f"/api/chat/sessions/{SID}?{query}").status_code == 200


# --- #22100: the list route and the messages route hold ONE bound ---------------------------------------------


def _routes():
    return ["/api/chat/sessions", f"/api/chat/sessions/{SID}"]


SESSIONS = [{"id": "a"}, {"id": "b"}, {"id": "c"}]


@pytest.fixture
def list_client(client, monkeypatch):
    from api.chat_sessions import get_current_user

    company = MagicMock()
    company.listing.side_effect = lambda sessions: {"sessions": list(sessions), "count": len(sessions)}
    monkeypatch.setattr(chat_sessions, "list_user_sessions", AsyncMock(return_value=list(SESSIONS)))
    monkeypatch.setattr(chat_sessions, "resolve_company_scope", AsyncMock(return_value=company))
    client.app.dependency_overrides[get_current_user] = lambda: {"username": "u"}
    return client


def test_both_routes_accept_the_bound(list_client):
    bound = chat_sessions_pagination.CHAT_MAX_PER_PAGE
    messages = list_client.get(f"/api/chat/sessions/{SID}?per_page={bound}")
    listing = list_client.get(f"/api/chat/sessions?per_page={bound}")

    assert messages.status_code == listing.status_code == 200
    assert messages.json()["data"]["per_page"] == bound
    assert listing.json()["data"]["per_page"] == bound  # echoed only once the list route honours the param


def test_list_without_params_is_the_full_unchanged_list(list_client):
    data = list_client.get("/api/chat/sessions").json()["data"]

    assert data["sessions"] == SESSIONS
    assert data["count"] == 3
    assert "page" not in data and "per_page" not in data


def test_list_page_slices_and_keeps_the_total_count(list_client):
    data = list_client.get("/api/chat/sessions?page=2&per_page=1").json()["data"]

    assert data["sessions"] == [{"id": "b"}]
    assert data["count"] == 3
    assert (data["page"], data["per_page"]) == (2, 1)


def test_list_missing_partner_is_filled_for_slicing(list_client):
    data = list_client.get("/api/chat/sessions?page=1").json()["data"]

    assert data["sessions"] == SESSIONS
    assert (data["page"], data["per_page"]) == (1, 50)


@pytest.mark.parametrize(
    "query",
    [f"per_page={chat_sessions_pagination.CHAT_MAX_PER_PAGE + 1}", "per_page=0", "page=0", "page=-1"],
)
def test_both_routes_refuse_past_the_bound_the_same_way(list_client, query):
    bound = chat_sessions_pagination.CHAT_MAX_PER_PAGE
    responses = [list_client.get(f"{path}?{query}") for path in _routes()]

    assert [r.status_code for r in responses] == [400, 400]
    reasons = {r.json()["detail"]["error"]["details"]["reason"] for r in responses}
    assert reasons == {f"page must be >= 1 and per_page 1-{bound}"}


def test_the_default_page_size_never_exceeds_a_small_bound(monkeypatch):
    """A bound below 50 caps the default, so a request leaning on it still passes the range check (#22100)."""
    import importlib.util

    monkeypatch.setenv("AUTOBOT_CHAT_MAX_PER_PAGE", "10")
    spec = importlib.util.spec_from_file_location("_pagination_small_bound", chat_sessions_pagination.__file__)
    small = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(small)
    assert small.CHAT_MAX_PER_PAGE == 10
    assert small.DEFAULT_PER_PAGE == 10
    assert small.resolve_list_page(1, None) == (1, 10)  # the default fills the missing partner and is accepted
    assert chat_sessions_pagination.DEFAULT_PER_PAGE == min(50, chat_sessions_pagination.CHAT_MAX_PER_PAGE)
