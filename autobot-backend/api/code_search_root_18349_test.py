# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18349: the code-search routes that take a root refuse one outside the request's source."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import code_search as mod
from api.codebase_analytics.endpoints import shared
from tests._behaviour_app import behaviour_client, build_app

_BASE = "/api/code-search"
_ROUTES = ["/index", "/analytics/declarations", "/analytics/duplicates", "/analytics/refactor-suggestions"]


@pytest.fixture
def source(tmp_path):
    """A source checkout with one folder in it, beside a folder that is not part of it."""
    root = tmp_path.resolve() / "source"
    (root / "pkg").mkdir(parents=True)
    (tmp_path.resolve() / "outside").mkdir()
    return root


@pytest.fixture
def client(source):
    """The real router and the real ``bind_root_to_source``; only what lies behind them is replaced."""
    overrides = {
        mod.get_current_user: lambda: {"username": "root", "role": "admin"},
        mod.check_admin_permission: lambda: True,
    }
    indexed = {"status": "success", "indexed_files": 0, "execution_time": 0.0}
    with (
        patch.object(shared, "resolve_source_root", AsyncMock(return_value=source)),
        patch.object(mod, "authorize_source_access", AsyncMock()),
        patch.object(mod, "index_project", AsyncMock(return_value=indexed)),
        patch.object(mod, "search_codebase", AsyncMock(return_value=[])),
        patch.object(mod, "analyze_all_declarations", AsyncMock(return_value=({}, [], {}))),
        patch.object(mod, "_get_code_search_agent", return_value=MagicMock()),
    ):
        yield behaviour_client(build_app(mod.router, _BASE, overrides))


def _post(client, route: str, root_path: str):
    return client.post(_BASE + route, json={"source_id": "src-a", "root_path": root_path})


@pytest.mark.parametrize("route", _ROUTES)
def test_a_root_outside_the_source_is_refused(client, source, route) -> None:
    for root_path in (str(source.parent / "outside"), "../outside", "pkg/../../outside"):
        response = _post(client, route, root_path)

        assert (response.status_code, response.json()) == (404, {"detail": "Code source not found"})


@pytest.mark.parametrize("route", _ROUTES)
def test_a_root_inside_the_source_is_accepted(client, source, route) -> None:
    for root_path in (str(source), "pkg"):
        assert _post(client, route, root_path).status_code == 200


@pytest.mark.parametrize("route", _ROUTES)
def test_the_answer_does_not_hold_the_servers_path_of_the_checkout(client, source, route) -> None:
    response = _post(client, route, "pkg")  # access to the source does not show where the server keeps it

    assert response.status_code == 200
    assert str(source) not in response.text
