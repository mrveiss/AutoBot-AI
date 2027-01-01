# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The role purge runs the tracked playbook and writes none (#18610)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

_BACKEND = Path(__file__).resolve().parents[2]
_PLAYBOOK = _BACKEND / "ansible" / "playbooks" / "purge-roles.yml"


@pytest.fixture()
def blue_green():
    """The real module (conftest stubs `services`); sys.modules is restored after."""
    before = dict(sys.modules)
    spec = importlib.util.spec_from_file_location("_real_blue_green_18610", _BACKEND / "services" / "blue_green.py")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        for key in set(sys.modules) - set(before):
            del sys.modules[key]
        sys.modules.update(before)


def test_the_purge_runs_the_tracked_playbook_with_its_variables(blue_green, tmp_path, monkeypatch) -> None:
    run = AsyncMock(return_value=None)
    monkeypatch.setattr(blue_green, "run_single_host_playbook", run)
    monkeypatch.setattr(blue_green, "released_units_by_role", lambda roles: {"redis": ["redis-stack-server"]})
    service = blue_green.BlueGreenService()
    service.ansible_dir = tmp_path

    assert asyncio.run(service._execute_purge_playbook("192.0.2.10", "autobot", 22, ["redis"])) is True

    assert run.await_args.args[1] == tmp_path / "playbooks" / "purge-roles.yml"
    roles_var, play_vars = run.await_args.kwargs["extra_vars"]
    assert roles_var == "purge_roles=redis"
    assert json.loads(play_vars) == {
        "purge_role_service_map": {"redis": ["redis-stack-server"]},
        "purge_install_root": FLEET_INSTALL_ROOT,
    }
    assert list(tmp_path.iterdir()) == []


def test_the_tracked_playbook_takes_the_variables_it_is_passed() -> None:
    text = _PLAYBOOK.read_text(encoding="utf-8")
    (play,) = yaml.safe_load(text)

    assert play["hosts"] == "all"
    assert play["vars"]["role_service_map"] == "{{ purge_role_service_map }}"
    assert "{{ purge_install_root }}/backend" in text and "{{ purge_install_root }}/frontend" in text
