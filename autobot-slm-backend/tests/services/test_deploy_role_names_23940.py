# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""deploy_role.yml refuses a role name no task handles, instead of reporting a success that did nothing (#23940)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .test_role_registry import DEFAULT_ROLES  # the real registry, past conftest's stubs

_DISPATCHER = "playbooks/deploy_role.yml"
_PLAY = yaml.safe_load((Path(__file__).resolve().parents[2] / "ansible" / _DISPATCHER).read_text(encoding="utf-8"))[0]


def _handled() -> set[str]:
    """The names in the tasks' own conditions."""
    return {name for task in _PLAY["tasks"] for name in re.findall(r"'([\w-]+)'", task["when"])}


def test_the_known_names_are_exactly_the_ones_a_task_handles() -> None:
    names = _PLAY["vars"]["deploy_role_names"]
    assert len(names) == len(set(names))
    assert set(names) == _handled()


def test_an_unknown_name_fails_before_anything_is_deployed() -> None:
    """In pre_tasks, so ahead of every role, and under any ``--tags`` selection."""
    (refusal,) = [t for t in _PLAY["pre_tasks"] if t.get("when") == "deploy_role not in deploy_role_names"]
    assert "deploy_role_names" in refusal["ansible.builtin.fail"]["msg"]
    assert refusal["tags"] == ["always"]


def test_every_registered_role_on_this_playbook_is_known() -> None:
    dispatched = {role["name"] for role in DEFAULT_ROLES if role.get("ansible_playbook") == _DISPATCHER}
    assert len(dispatched) >= 5, "the registry's roles were not read"
    assert dispatched <= set(_PLAY["vars"]["deploy_role_names"])
