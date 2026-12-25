# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A request header never names a user or a role (#23767).

``X-User-Role`` used to log its sender in with the role it named wherever ``development.debug`` was set.
The setting was read with a lookup that never found it, so the login was dormant rather than closed.
It is removed: the header is ignored whatever the configuration says.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


def _middleware(module):
    cls = module.AuthenticationMiddleware
    middleware = cls.__new__(cls)
    middleware.enable_auth = True
    middleware.get_session = lambda _session_id: None
    return middleware


@pytest.mark.parametrize("role", ["admin", "ADMIN", "superadmin", "user"])
def test_a_role_header_authenticates_no_one_even_in_debug_mode(real_auth_middleware, monkeypatch, role):
    debug_on = SimpleNamespace(
        get=lambda key, default=None: True if key == "development.debug" else default,
        get_nested=lambda path, default=None: True if path == "development.debug" else default,
    )
    monkeypatch.setattr(real_auth_middleware, "config", debug_on)
    request = SimpleNamespace(headers={"X-User-Role": role})

    assert _middleware(real_auth_middleware).get_user_from_request(request) is None


def test_a_session_still_authenticates_and_keeps_its_own_role(real_auth_middleware):
    middleware = _middleware(real_auth_middleware)
    created_at = datetime.now(tz=timezone.utc).isoformat()
    session = {"user_data": {"username": "alice", "role": "user"}, "created_at": created_at}
    middleware.get_session = {"s-1": session}.get
    request = SimpleNamespace(headers={"X-Session-ID": "s-1", "X-User-Role": "admin"})

    user = middleware.get_user_from_request(request)

    assert (user["username"], user["role"], user["auth_method"]) == ("alice", "user", "session")
