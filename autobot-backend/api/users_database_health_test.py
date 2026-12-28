# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's health answer names its users database (#23431)."""

from __future__ import annotations

import ast
import asyncio

import pytest

import api.users_database_health as probe_module
from api.system_health import KnownProbes, list_registered_probes
from autobot_shared.paths import project_root


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        ("healthy", None, "ok"),
        ("disabled", None, "not_applicable"),
        ("unhealthy", "ConnectionRefusedError", "down"),
        ("unhealthy", "TimeoutError", "degraded"),
    ],
)
def test_each_state_has_its_probe_status(monkeypatch, status, error, expected):
    async def _found():
        return {"status": status, "error": error, "pool": {"size": 5} if status == "healthy" else {}}

    monkeypatch.setattr(probe_module, "check_database_health", _found)
    health = asyncio.run(probe_module.probe_users_database())
    assert health.status == expected
    assert (error or "") in (health.detail or "")


def test_the_running_application_registers_the_probe():
    """Registration is an import side effect, so the startup import is what makes it live."""
    registry = project_root() / "autobot-backend/initialization/router_registry/core_routers.py"
    tree = ast.parse(registry.read_text(encoding="utf-8"))
    imported = {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
    assert "api.users_database_health" in imported
    assert KnownProbes.USERS_DATABASE.value in list_registered_probes()
