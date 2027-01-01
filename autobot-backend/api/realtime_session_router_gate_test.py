# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The realtime voice router is gated (#16375). Split from ``realtime_session_test.py``, which reached its size limit."""

from __future__ import annotations


class TestRouterIsGated:
    """#16375 -- these routes spend money and invoke tools; none of them is open.

    Asserted against the router's declared dependencies rather than a response
    code, because ``get_auth_middleware`` is a process-global singleton that
    sibling tests stub: a 200 here would say more about test order than about
    the gate.
    """

    @staticmethod
    def _deps(deps) -> set:
        """The dependency callables themselves, not their names.

        The repo's conftest installs an ``auth_middleware`` stub, so under pytest
        ``check_admin_permission.__name__`` is ``_check_admin_permission_stub``. A
        name assertion would therefore be checking the test double. Identity holds
        under the stub and in production alike, because the router and this test
        import the same symbol either way.
        """
        return {d.dependency for d in (deps or [])}

    def test_router_requires_authentication(self):
        from api.realtime_session import router
        from api.user_management.dependencies import get_current_user

        assert get_current_user in self._deps(router.dependencies)

    def test_patch_providers_requires_admin(self):
        """set_active_provider changes the provider for every session, not the caller's."""
        from api.realtime_session import router
        from auth_middleware import check_admin_permission

        patch_routes = [
            r
            for r in router.routes
            if getattr(r, "path", "") == "/providers" and "PATCH" in getattr(r, "methods", set())
        ]
        assert len(patch_routes) == 1, f"expected exactly one PATCH /providers, found {len(patch_routes)}"
        assert check_admin_permission in self._deps(patch_routes[0].dependencies)

    def test_tool_dispatch_is_not_reachable_anonymously(self):
        """POST /tools/call dispatches an arbitrary named MCP tool (#16375).

        It carries no gate of its own, so what protects it is the router-level
        dependency -- this asserts the route exists and that the gate reaches it.
        """
        from api.realtime_session import router
        from api.user_management.dependencies import get_current_user

        tool_routes = [r for r in router.routes if getattr(r, "path", "") == "/tools/call"]
        assert len(tool_routes) == 1
        assert get_current_user in self._deps(tool_routes[0].dependencies)
