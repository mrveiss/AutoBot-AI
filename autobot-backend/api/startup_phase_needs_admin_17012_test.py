# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#17012: changing the start-up phase needs an administrator.

The route puts its caller's text in the list every start-up socket reads out. The REAL admin gate answers
here (under pytest ``auth_middleware`` is a stub that admits everyone); only the identity it reads is stood in.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import startup
from testkit.canonical_gate import no_user_middleware, real_admin_gate

_CHANGE = {"phase": "loading_knowledge", "message": "text from the caller", "progress": 55}


def _post_as(user) -> int:
    middleware = no_user_middleware()
    middleware.get_user_from_request.return_value = user
    app = FastAPI()
    app.include_router(startup.router, prefix="/api/startup")
    with real_admin_gate(middleware) as wire:
        return wire(TestClient(app)).post("/api/startup/phase", params=_CHANGE).status_code


@pytest.fixture
def state(monkeypatch):
    """A start-up state of this test's own, so nothing it adds stays behind."""
    own = {**startup.startup_state, "messages": [], "progress": 0, "websocket_clients": set()}
    monkeypatch.setattr(startup, "startup_state", own)
    return own


def _person(role: str) -> dict:
    return {"username": role, "role": role, "user_id": "u-17012", "id": "u-17012", "auth_method": "session"}


@pytest.mark.parametrize(("user", "answer"), [(None, 401), (_person("user"), 403)], ids=["nobody", "not an admin"])
def test_a_refused_caller_changes_nothing(state, user, answer: int) -> None:
    assert _post_as(user) == answer
    assert state["messages"] == []
    assert state["progress"] == 0


def test_an_administrator_changes_the_phase(state) -> None:
    assert _post_as(_person("admin")) == 200
    assert [entry["message"] for entry in state["messages"]] == [_CHANGE["message"]]
    assert state["progress"] == _CHANGE["progress"]
