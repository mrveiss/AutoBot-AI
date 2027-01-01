# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The speech terms routes: the caller's own list, behind the login (#20099)."""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import users_speech_terms as routes
from api.schemas_speech_terms import SpeechTermsUpdate
from api.users import router as users_router
from auth_middleware import get_current_user

_PATH = "/api/users/me/speech-terms"


def _client(user_id: str | None) -> TestClient:
    app = FastAPI()
    app.include_router(users_router, prefix="/api")
    if user_id:
        app.dependency_overrides[get_current_user] = lambda: {"user_id": user_id}
    return TestClient(app)


@pytest.fixture
def lists(monkeypatch) -> dict:
    data: dict[str, list[str]] = {}

    async def read(user_id):
        return data.get(user_id, [])

    async def save(user_id, terms):
        data[user_id] = terms
        return terms

    monkeypatch.setattr(routes, "read_terms", read)
    monkeypatch.setattr(routes, "save_terms", save)
    return data


def test_each_caller_reads_and_writes_only_their_own_list(lists):
    assert _client("u1").put(_PATH, json={"terms": ["Zorblat"]}).json()["terms"] == ["Zorblat"]
    assert _client("u1").get(_PATH).json()["terms"] == ["Zorblat"]
    assert _client("u2").get(_PATH).json()["terms"] == []
    assert list(lists) == ["u1"]


def test_without_a_login_nothing_is_read(lists):
    def refuse():
        raise HTTPException(status_code=401)

    client = _client(None)
    client.app.dependency_overrides[get_current_user] = refuse
    assert client.get(_PATH).status_code == 401
    assert client.put(_PATH, json={"terms": []}).status_code == 401


@pytest.mark.asyncio
async def test_a_refused_list_answers_422_with_a_code_and_no_term():
    with pytest.raises(HTTPException) as caught:
        await routes.put_speech_terms(SpeechTermsUpdate(terms=["Zorblat\x07"]), current_user={"user_id": "u1"})
    assert caught.value.status_code == 422
    assert caught.value.detail["code"] == "control_characters"
    assert "Zorblat" not in str(caught.value.detail)


@pytest.mark.asyncio
async def test_a_store_failure_says_so_without_the_exception_text(monkeypatch):
    monkeypatch.setattr(routes, "read_terms", AsyncMock(side_effect=ValueError("stored-detail")))
    with pytest.raises(HTTPException) as caught:
        await routes.get_speech_terms(current_user={"user_id": "u1"})
    assert caught.value.status_code == 503
    assert "stored-detail" not in str(caught.value.detail)
