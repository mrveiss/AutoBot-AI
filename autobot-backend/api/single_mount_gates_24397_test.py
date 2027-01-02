# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each formerly twice-mounted router declares its own permission on every route (#24397).

None of the parents that included them adds a dependency, and each is now mounted once by the registry, so the
router object is the whole of the permission. Where each answers is checked against the real app in
``repo_tests/no_duplicate_route_registration_16908_test.py``.
"""

import importlib

import pytest

from autobot_shared.api_routing.router_routes import effective_routes

_GATES = [
    ("api.knowledge_ai_stack", "get_current_user"),
    ("api.knowledge_debug", "check_admin_permission"),
    ("api.knowledge_maintenance", "check_admin_permission"),
    ("api.terminal_tools", "check_admin_permission"),
    ("services.knowledge_sync_service", "check_admin_permission"),
]


def _calls(dependant) -> set:
    found = set()
    for child in dependant.dependencies:
        found.add(child.call)
        found |= _calls(child)
    return found


@pytest.mark.parametrize(("module_name", "gate_name"), _GATES)
def test_every_route_declares_its_gate(module_name: str, gate_name: str) -> None:
    module = importlib.import_module(module_name)
    gate = getattr(module, gate_name)
    routes = [mounted.route for mounted in effective_routes(module.router)]

    assert routes, f"{module_name}: no route read"
    assert [route.path for route in routes if gate not in _calls(route.dependant)] == []
