# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``deploy.sh`` no longer updates Python packages; the SLM's updater applies the same minimum versions (#23870)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_REPO = Path(__file__).resolve().parents[2]
_ANSIBLE = _REPO / "autobot-slm-backend" / "ansible"
_FLOORS = {"keras": (3, 12, 0), "marshmallow": (3, 26, 2), "urllib3": (2, 6, 0), "werkzeug": (3, 1, 4)}


def _script() -> str:
    return (_ANSIBLE / "deploy.sh").read_text(encoding="utf-8")


def test_both_options_refuse_and_name_the_updater() -> None:
    (options,) = re.findall(r"^ +(--patch-dependencies\S*)\)\n +patch_dependencies\n +;;$", _script(), re.MULTILINE)
    assert options.split("|") == ["--patch-dependencies", "--patch-dependencies-check"]
    (body,) = re.findall(r"^patch_dependencies\(\) \{\n(.*?)^\}$", _script(), re.MULTILINE | re.DOTALL)
    assert re.fullmatch(r' +error_exit ".*Maintenance > Updates > Code Sync.*"\n', body)


def test_the_script_does_not_run_the_playbook() -> None:
    assert "rollback-dependencies.yml" in _script(), "the scan does not see the playbooks the script runs"
    assert "patch-dependencies.yml" not in _script()


@pytest.mark.parametrize("package", _FLOORS)
def test_the_updater_has_the_minimum_versions_the_role_stated(package: str) -> None:
    shared = (_REPO / "constraints" / "shared.txt").read_text(encoding="utf-8")
    (floor,) = re.findall(rf"^{package}>=([\d.]+)", shared, re.MULTILINE)
    assert tuple(int(part) for part in floor.split(".")) >= _FLOORS[package]
    role = yaml.safe_load((_ANSIBLE / "roles/dependency_patching/defaults/main.yml").read_text(encoding="utf-8"))
    assert package not in role["python_security_updates"], "one home"
