# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The harness's service stubs are awaitable where the real service is async, and plain where it is sync (#23141)."""

from __future__ import annotations

import asyncio
import inspect
import sys

import pytest
from _slm_module_stub import ModuleStub


def _stub(name: str) -> ModuleStub:
    module = sys.modules.get(f"services.{name}")
    if not isinstance(module, ModuleStub):
        pytest.skip(f"services.{name} is not the harness stub in this run")
    return module


def test_an_awaited_drift_report_unpacks_without_a_local_patch() -> None:
    results, checked_at = asyncio.run(_stub("full_tree_drift").compute_all_components_drift())

    assert results == [] and checked_at == ""


def test_an_awaited_lookup_resolves_to_nothing_found() -> None:
    assert asyncio.run(_stub("code_status").get_latest_code_version(None)) is None
    assert asyncio.run(_stub("role_registry").get_role(None, "any")) is None


def test_a_sync_service_function_stays_sync() -> None:
    assert not inspect.iscoroutinefunction(_stub("code_status").reported_code_status)
    assert not inspect.iscoroutinefunction(_stub("service_restart").build_service_ssh_base_cmd)
