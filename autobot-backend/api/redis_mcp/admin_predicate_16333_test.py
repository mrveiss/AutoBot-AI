# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis MCP router decides admin with the one predicate (#16333).

Its literal ``role in ("admin", "superadmin")`` refused "Admin" and a ``Role`` member that the
rest of the backend admits.
"""

from api.redis_mcp.router import _is_admin
from autobot_shared.auth.permissions import Role


def test_admins_in_any_spelling():
    for role in ("admin", "superadmin", "Admin", "SUPERADMIN", Role.ADMIN):
        assert _is_admin({"role": role, "auth_method": "jwt"}), role


def test_an_admin_role_alone_is_not_an_admin():
    """#18122: a run or device token, or no stated sign-in, gets the user limits; auth disabled keeps the reach."""
    for method in (None, "run_jwt", "device_jwt", "something-new"):
        assert not _is_admin({"role": "admin", "auth_method": method}), method
    assert _is_admin({"role": "admin", "auth_disabled": True})
    assert _is_admin({"role": "admin", "auth_method": "session"})


def test_non_admins_and_no_role():
    for user in ({"role": "user"}, {"role": "service"}, {}, {"role": None}):
        assert not _is_admin(user), user
