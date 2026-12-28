# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A timeout that cannot be read does not keep the stand-alone knowledge MCP server from starting (#15709)."""

import importlib.util
import inspect

import pytest

from autobot_shared.env_registry import REGISTRY
from autobot_shared.paths import project_root

_SERVER = "autobot-infrastructure/shared/mcp/tools/knowledge-base-mcp/autobot_knowledge_mcp/server.py"


def _server():
    """A fresh copy of the server's module: it reads the environment when it is loaded."""
    spec = importlib.util.spec_from_file_location("autobot_knowledge_mcp_server_15709", project_root() / _SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "raw, seconds",
    [(None, 30), ("", 30), (" ", 30), ("abc", 30), ("1.5", 30), ("45", 45), ("0", 1), ("-5", 1), ("301", 300)],
)
def test_the_server_starts_with_any_timeout(monkeypatch, raw, seconds):
    monkeypatch.delenv("AUTOBOT_KB_TIMEOUT", raising=False)
    if raw is not None:
        monkeypatch.setenv("AUTOBOT_KB_TIMEOUT", raw)
    assert _server().KB_TIMEOUT == seconds


def test_the_copy_agrees_with_the_registry():
    """The package cannot read the registry, so this is what keeps its default and its range the same."""
    declared = REGISTRY["AUTOBOT_KB_TIMEOUT"]
    copy = inspect.signature(_server()._timeout_seconds).parameters
    assert copy["default"].default == declared.default
    assert (copy["lowest"].default, copy["highest"].default) == declared.range
