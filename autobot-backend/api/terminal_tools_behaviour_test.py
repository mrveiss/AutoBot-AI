# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.terminal_tools`` routes as the registry mounts them (#22754).

Replaces the ``inspect.getsource`` assertions on ``install_tool``, ``check_tool_installed``, ``validate_command`` and
``get_package_managers`` in ``TestBatch56`` and ``TestBatch57TerminalMigrations``. Those tests imported the handlers
from ``api.terminal``, which stopped exporting them when they moved to ``api/terminal_tools.py`` (#185). The router is
mounted at ``/api`` by the terminal registry alone (#24397), with ``error_code_prefix="TERMINAL_TOOLS"``. The system
command agent is a double, so no package is installed and no command is run.
"""

from __future__ import annotations

import sys
from functools import partial
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import terminal_tools as terminal_tools_api
from tests._behaviour_app import LEAK, assert_error_envelope, behaviour_client, build_app

_error = partial(assert_error_envelope, prefix="TERMINAL_TOOLS")  # error_code_prefix on the four tool handlers
_TOOLS = "/api"
_MANAGERS = {"apt": {"install": "apt install"}, "dnf": {"install": "dnf install"}}


@pytest.fixture
def agent(monkeypatch) -> SimpleNamespace:
    """The system command agent double, installed where the handlers import it from."""
    double = SimpleNamespace(
        PACKAGE_MANAGERS=_MANAGERS,
        install_tool=AsyncMock(return_value={"success": True}),
        check_tool_installed=AsyncMock(return_value={"installed": True}),
        validate_command_safety=AsyncMock(return_value={"safe": True}),
        detect_package_manager=AsyncMock(return_value="apt"),
    )
    module = ModuleType("agents.system_command_agent")
    module.SystemCommandAgent = lambda: double
    if "agents" not in sys.modules:
        monkeypatch.setitem(sys.modules, "agents", ModuleType("agents"))
        sys.modules["agents"].__path__ = []
    monkeypatch.setitem(sys.modules, "agents.system_command_agent", module)
    return double


@pytest.fixture
def client(agent):
    gates = {
        terminal_tools_api.check_admin_permission: lambda: True,
        terminal_tools_api.require_ws_terminal: lambda: None,
    }
    return behaviour_client(build_app(terminal_tools_api.router, _TOOLS, gates))


_ROUTES = [
    ("install_tool", "post", "install-tool", {"json": {"tool_name": "jq"}}, "install_tool"),
    ("check_tool_installed", "post", "check-tool", {"params": {"tool_name": "jq"}}, "check_tool_installed"),
    ("validate_command", "post", "validate-command", {"params": {"command": "ls"}}, "validate_command_safety"),
    ("get_package_managers", "get", "package-managers", {}, "detect_package_manager"),
]


@pytest.mark.parametrize(("operation", "method", "path", "kwargs", "failing"), _ROUTES, ids=[r[0] for r in _ROUTES])
def test_a_failing_agent_is_a_fixed_500_envelope_that_never_leaks(
    client, agent, operation, method, path, kwargs, failing
):
    getattr(agent, failing).side_effect = RuntimeError(LEAK)

    response = getattr(client, method)(f"{_TOOLS}/{path}", **kwargs)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


def test_installing_a_tool_passes_the_request_to_the_agent_and_returns_its_result(client, agent) -> None:
    response = client.post(f"{_TOOLS}/install-tool", json={"tool_name": "jq", "install_method": "apt"})

    assert (response.status_code, response.json()) == (200, {"success": True})
    info, target = agent.install_tool.await_args.args
    assert (info["name"], info["package_name"]) == ("jq", "jq")
    assert (info["install_method"], info["update_first"]) == ("apt", True)
    assert target == "default"


def test_checking_and_validating_return_the_agent_answer(client, agent) -> None:
    checked = client.post(f"{_TOOLS}/check-tool", params={"tool_name": "jq"})
    validated = client.post(f"{_TOOLS}/validate-command", params={"command": "rm -rf /"})

    assert checked.json() == {"installed": True}
    assert validated.json() == {"safe": True}
    agent.check_tool_installed.assert_awaited_once_with("jq")
    agent.validate_command_safety.assert_awaited_once_with("rm -rf /")


def test_the_package_manager_list_names_the_detected_and_every_known_manager(client) -> None:
    body = client.get(f"{_TOOLS}/package-managers").json()

    assert body == {"detected": "apt", "available": ["apt", "dnf"], "package_managers": _MANAGERS}


def test_a_tool_route_without_its_required_input_is_a_422(client) -> None:
    assert client.post(f"{_TOOLS}/check-tool").status_code == 422
    assert client.post(f"{_TOOLS}/install-tool", json={}).status_code == 422
