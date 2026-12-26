# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Config revisions need the rights the settings need, and are masked when returned (#23909).

The gate is the real ``check_admin_permission``, as in ``test_settings_anonymous_16278.py``.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import config_revisions, settings_config
from api.settings_route_posture_test import _classify, _dependency_calls
from api.user_management.dependencies import get_db_session
from autobot_shared.api_routing.router_routes import effective_routes
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER

_ID = uuid.UUID(int=23909)  # fixed: it is in the test ids, which every test worker must agree on
_LIST = "/config-revisions/system/settings"
_ROUTES = (("GET", _LIST), ("GET", f"{_LIST}/{_ID}"), ("POST", f"{_LIST}/{_ID}/rollback"))
_PLANTED = "-".join(["pw", "23909"])  # built at runtime, so no scanner reads it as a credential


async def _fake_session():
    yield MagicMock()


def _old_row() -> SimpleNamespace:
    """A row as stored before nested masking: the credential is in it, three levels down."""
    held = {"backend": {"nodes": [{"name": "a", "password": _PLANTED}]}}
    return SimpleNamespace(
        id=_ID,
        entity_type="system",
        entity_id="settings",
        before_config=held,
        after_config=held,
        changed_keys=[],
        source="api",
        created_by="operator",
        created_at=None,
        updated_at=None,
    )


@pytest.fixture
def client(real_auth_middleware, monkeypatch):
    """The revisions router behind the real admin gate; ``identity.user`` is who it sees."""
    identity = SimpleNamespace(user=None)
    middleware = SimpleNamespace(get_user_from_request=lambda _request: identity.user)
    monkeypatch.setattr(real_auth_middleware, "get_auth_middleware", lambda: middleware)
    app = FastAPI()
    app.include_router(config_revisions.router)
    app.dependency_overrides[get_db_session] = _fake_session
    app.dependency_overrides[settings_config.check_admin_permission] = real_auth_middleware.check_admin_permission
    return TestClient(app), identity


def test_every_revision_route_is_admin_gated():
    observed = {
        (method, mounted.path): _classify(_dependency_calls(mounted.route.dependant))
        for mounted in effective_routes(config_revisions.router)
        for method in mounted.methods - {"HEAD"}
    }

    assert len(observed) == len(_ROUTES), observed
    assert set(observed.values()) == {"admin"}, observed


@pytest.mark.parametrize("user,status_code", [(None, 401), ({"username": "viewer", "role": "user"}, 403)])
@pytest.mark.parametrize("method,path", _ROUTES)
def test_a_caller_who_is_not_an_admin_reaches_no_revision(client, method, path, user, status_code):
    test_client, identity = client
    identity.user = user
    with patch.object(config_revisions, "ConfigRevisionService") as service:
        response = test_client.request(method, path)

    assert response.status_code == status_code, response.text
    service.assert_not_called()


@pytest.mark.parametrize("path", [_LIST, f"{_LIST}/{_ID}"])
def test_a_stored_revision_is_masked_when_returned_and_not_changed(client, path):
    test_client, identity = client
    identity.user = {"username": "operator", "role": "admin"}
    row = _old_row()
    with patch.object(config_revisions, "ConfigRevisionService") as service:
        service.return_value.get_revisions = AsyncMock(return_value=[row])
        service.return_value.get_revision = AsyncMock(return_value=row)
        response = test_client.get(path)

    assert response.status_code == 200, response.text
    assert _PLANTED not in response.text and REDACTED_PLACEHOLDER in response.text
    assert row.after_config["backend"]["nodes"][0]["password"] == _PLANTED
