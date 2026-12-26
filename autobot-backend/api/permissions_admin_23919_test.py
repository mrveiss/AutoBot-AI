# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The /permissions routes take admin status from the verified user; base rules stay (#23919)."""

from unittest.mock import patch

import pytest
from fastapi import HTTPException

from api import permissions
from api.schemas_system import PermissionAddRuleRequest, PermissionModeRequest, PermissionRemoveRuleRequest
from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionMode
from security.permission_ruleset import SOURCE_RULESET
from services.permission_matcher import MatchResult, PermissionMatcher


@pytest.fixture
def shared():
    """A matcher on the base ruleset, standing in for the shared one; records how it was asked for."""
    matcher = PermissionMatcher(rules_file=str(project_root() / SOURCE_RULESET), mode=PermissionMode.DEFAULT)

    def get(is_admin: bool = False, reload: bool = False) -> PermissionMatcher:
        matcher.is_admin = is_admin
        return matcher

    with patch.object(permissions, "get_permission_matcher", get):
        yield matcher


def test_no_route_reads_admin_status_from_the_request() -> None:
    read = {
        (route.path, param.name)
        for route in permissions.router.routes
        for param in [*route.dependant.query_params, *route.dependant.header_params, *route.dependant.body_params]
    }

    assert read, "the routes declare parameters; an empty sweep reads nothing"
    assert not {path for path, name in read if "admin" in name.replace("admin_check", "")}
    for model in (PermissionAddRuleRequest, PermissionModeRequest, PermissionRemoveRuleRequest):
        assert not [field for field in model.model_fields if "admin" in field]


@pytest.mark.asyncio
async def test_a_verified_admin_may_add_an_allow_rule(shared: PermissionMatcher) -> None:
    request = PermissionAddRuleRequest(tool="Bash", pattern="ls *", action="allow", description="")

    await permissions.add_permission_rule(request, admin_check=True)

    # ``True`` itself: admin status read from a request parameter would leave another object here.
    assert shared.is_admin is True
    assert shared.match("Bash", "ls -la")[0] == MatchResult.ALLOW


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern, verdict", [("reboot", MatchResult.DENY), ("curl *", MatchResult.ASK)])
async def test_a_base_deny_or_ask_rule_cannot_be_removed(shared: PermissionMatcher, pattern: str, verdict) -> None:
    with pytest.raises(HTTPException) as refused:
        await permissions.remove_permission_rule(
            PermissionRemoveRuleRequest(tool="Bash", pattern=pattern), admin_check=True
        )

    assert refused.value.status_code == 404
    assert shared.match("Bash", pattern.replace("*", "x"))[0] == verdict


@pytest.mark.asyncio
async def test_contrast_an_added_ask_rule_can_be_removed(shared: PermissionMatcher) -> None:
    await permissions.add_permission_rule(
        PermissionAddRuleRequest(tool="Bash", pattern="extra *", action="ask", description=""), admin_check=True
    )

    await permissions.remove_permission_rule(
        PermissionRemoveRuleRequest(tool="Bash", pattern="extra *"), admin_check=True
    )

    assert shared.match("Bash", "extra x")[0] == MatchResult.DEFAULT
