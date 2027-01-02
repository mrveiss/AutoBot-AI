# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24383: one stored review is read behind the same check as the rest of its router, by a well-formed id."""

import importlib
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import load_real_auth_middleware

_REVIEW_ID = "00000000-0000-4000-8000-000000024383"
_STORED = {"id": _REVIEW_ID, "total_comments": 0}


@pytest.fixture
def client(monkeypatch):
    """A client whose gate is the production code; ``identity.user`` is the human it resolves."""
    real = load_real_auth_middleware()
    monkeypatch.setitem(sys.modules, "auth_middleware", real)
    monkeypatch.delitem(sys.modules, "api.analytics_code_review", raising=False)
    routes = importlib.import_module("api.analytics_code_review")
    identity = SimpleNamespace(user=None)
    monkeypatch.setattr(real, "resolve_human_user", AsyncMock(side_effect=lambda _request: identity.user))
    redis = MagicMock()
    redis.get.return_value = json.dumps(_STORED)
    redis.keys.return_value = ["code_review:result:default:" + _REVIEW_ID]
    monkeypatch.setattr("autobot_shared.redis_client.get_redis_client", lambda **_kwargs: redis)
    app = FastAPI()
    app.include_router(routes.router, prefix="/code-review")
    yield TestClient(app, raise_server_exceptions=False), identity, redis
    sys.modules.pop("api.analytics_code_review", None)


def _person(role: str) -> dict:
    return {"username": role, "role": role, "user_id": "u-24383", "id": "u-24383", "auth_method": "jwt"}


def test_an_ordinary_user_is_refused(client) -> None:
    test_client, identity, redis = client
    identity.user = _person("user")

    assert test_client.get(f"/code-review/review/{_REVIEW_ID}").status_code == 403
    assert not redis.method_calls


@pytest.mark.parametrize("query", ["", "?source_id=source-a"])
def test_an_administrator_gets_the_stored_review(client, query: str) -> None:
    test_client, identity, _redis = client
    identity.user = _person("admin")

    response = test_client.get(f"/code-review/review/{_REVIEW_ID}{query}")

    assert response.status_code == 200
    assert response.json() == _STORED


@pytest.mark.parametrize("address", ["not-a-review-id", f"{_REVIEW_ID}?source_id=a%20b"])
def test_a_malformed_id_is_refused_before_any_lookup(client, address: str) -> None:
    test_client, identity, redis = client
    identity.user = _person("admin")

    assert test_client.get(f"/code-review/review/{address}").status_code == 422
    assert not redis.method_calls
