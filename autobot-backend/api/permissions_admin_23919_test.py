# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The /permissions routes read rules and never change them; admin status is the verified user's (#23919)."""

from unittest.mock import patch

import pytest

from api import permissions
from api.schemas_system import CheckCommandRequest
from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionMode
from security.permission_ruleset import SOURCE_RULESET
from services.permission_matcher import PermissionMatcher

_ROUTES = {(method, route.path) for route in permissions.router.routes for method in route.methods}


def test_no_route_changes_a_rule_or_the_mode() -> None:
    changing = {(method, path) for method, path in _ROUTES if method != "GET"}

    assert ("GET", "/permissions/rules") in _ROUTES, "an empty route table proves nothing"
    assert changing == {
        ("POST", "/permissions/check"),
        ("POST", "/permissions/memory"),
        ("DELETE", "/permissions/memory/{project_path:path}"),
    }


def test_no_route_reads_admin_status_from_the_request() -> None:
    read = {
        (route.path, param.name)
        for route in permissions.router.routes
        for param in [*route.dependant.query_params, *route.dependant.header_params, *route.dependant.body_params]
    }

    assert read, "the routes declare parameters; an empty sweep reads nothing"
    assert not {path for path, name in read if "admin" in name.replace("admin_check", "")}


@pytest.mark.asyncio
async def test_a_base_ask_rule_is_listed_and_no_route_removes_it() -> None:
    matcher = PermissionMatcher(rules_file=str(project_root() / SOURCE_RULESET), mode=PermissionMode.DEFAULT)

    with patch.object(permissions, "get_permission_matcher", lambda is_admin=False: matcher):
        listed = await permissions.get_permission_rules(admin_check=True)

    assert "curl *" in [rule.pattern for rule in listed.ask]
    assert ("DELETE", "/permissions/rules") not in _ROUTES
    assert matcher.remove_rule("Bash", "curl *") is False


@pytest.mark.asyncio
async def test_the_preview_answers_as_the_executor_would_not_as_an_administrator() -> None:
    matcher = PermissionMatcher(rules_file=str(project_root() / SOURCE_RULESET), mode=PermissionMode.BYPASS)

    def shared(is_admin: bool = False) -> PermissionMatcher:
        matcher.is_admin = is_admin
        return matcher

    with patch.object(permissions, "get_permission_matcher", shared):
        answer = await permissions.check_command(CheckCommandRequest(command="curl x", tool="Bash"), admin_check=True)

    assert answer.result == "ask"
