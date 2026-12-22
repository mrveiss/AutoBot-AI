# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Every path that installs the NPU worker manifest first installs what its pillow source build needs (#23538).

autobot-npu-worker/requirements.txt builds pillow from an upstream commit (#23594); a build without the codec
headers silently drops codecs or fails. roles/npu-worker/tasks/main.yml is the reference list.
"""

from pathlib import Path

import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_ANSIBLE = _ROOT / "autobot-slm-backend" / "ansible"
_NEEDED = {
    "build-essential",
    "python3-dev",
    "pkgconf",
    "libjpeg-dev",
    "zlib1g-dev",
    "libwebp-dev",
    "libtiff-dev",
    "libfreetype-dev",
    "liblcms2-dev",
    "libopenjp2-7-dev",
}


def _tasks(path: Path) -> list[dict]:
    plays = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [task for play in plays for task in play.get("tasks", [])]


def _apt_names(task: dict) -> set[str]:
    module = task.get("apt") or task.get("ansible.builtin.apt") or {}
    return set(module.get("name", [])) if isinstance(module.get("name"), list) else set()


def _packages_installed_before(path: Path, marker: str) -> set[str]:
    names: set[str] = set()
    for task in _tasks(path):
        if marker in str(task.get("name", "")) + str(task.get("command", "")) + str(task.get("pip", "")):
            return names
        names |= _apt_names(task)
    raise AssertionError(f"{path.name}: no task mentions {marker!r}")


def test_the_native_npu_play_installs_the_pillow_build_prerequisites_before_the_manifest():
    path = _ANSIBLE / "playbooks" / "deploy-native-services.yml"
    plays = yaml.safe_load(path.read_text(encoding="utf-8"))
    npu = next(p for p in plays if p.get("hosts") == "npu")
    names: set[str] = set()
    for task in npu["tasks"]:
        if "autobot-npu-worker/requirements.txt" in str(task.get("pip", "")):
            break
        names |= _apt_names(task)
    else:
        raise AssertionError("the NPU play no longer installs the manifest")
    assert _NEEDED <= names, sorted(_NEEDED - names)


def test_the_fleet_updater_installs_them_before_it_installs_the_npu_manifest():
    path = _ANSIBLE / "playbooks" / "update-all-nodes.yml"
    names = _packages_installed_before(path, "NPU | Install Python dependencies")
    assert _NEEDED <= names, sorted(_NEEDED - names)


def test_the_reference_role_list_is_what_the_other_two_copy():
    names = set()
    role_tasks = yaml.safe_load((_ANSIBLE / "roles" / "npu-worker" / "tasks" / "main.yml").read_text(encoding="utf-8"))
    for task in role_tasks:  # a role's task file is a task list, not a list of plays
        names |= _apt_names(task)
    assert _NEEDED <= names, sorted(_NEEDED - names)
