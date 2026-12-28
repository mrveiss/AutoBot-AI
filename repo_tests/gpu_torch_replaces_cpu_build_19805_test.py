# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19805: on a GPU host the torch install replaces a CPU build, using the task's real pip flags."""

from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import venv
import zipfile
from pathlib import Path

import yaml
from repo_tests._paths import repo_root
from repo_tests.backend_role_tasks import provision_tasks

_ROLE = "autobot-slm-backend/ansible/roles/backend"
_GROUP_VARS = "autobot-slm-backend/ansible/inventory/group_vars/all.yml"
_TASK = "Backend | Install CUDA torch requirements"


def _install_argv() -> list[str]:
    found = [t for t in provision_tasks() if str(t.get("name", "")).startswith(_TASK)]
    assert len(found) == 1
    return found[0]["ansible.builtin.command"]["argv"]


def _wheel(where: Path, version: str, requires: str = "") -> None:
    info = f"torch-{version}.dist-info"
    files = {
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: torch\nVersion: {version}\n"
        + (requires and f"Requires-Dist: {requires}\n"),
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = [
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(c.encode()).digest()).rstrip(b'=').decode()},{len(c)}"
        for n, c in files.items()
    ]
    with zipfile.ZipFile(where / f"torch-{version}-py3-none-any.whl", "w") as whl:
        for name, content in files.items():
            whl.writestr(name, content)
        whl.writestr(f"{info}/RECORD", "\n".join([*record, f"{info}/RECORD,,"]) + "\n")


def _installed_after(
    tmp_path: Path, flags: list[str], installed: str, offered: str, wanted: str = "torch==2.14.1", requires: str = ""
) -> str:
    """Install ``installed``, then ask pip for ``wanted``, with ``offered`` on the index.

    ``requires`` is a dependency of the offered build that the index does not have.
    """
    env_dir = tmp_path / "venv"
    venv.create(env_dir, with_pip=True)
    py = env_dir / "bin/python"
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _wheel(first, installed)
    _wheel(second, offered, requires)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
    base = [str(py), "-m", "pip", "install", "-q", "--no-index", "--disable-pip-version-check"]
    subprocess.run([*base, "--find-links", str(first), "torch==2.14.1"], check=True, env=env)
    done = subprocess.run([*base, *flags, "--find-links", str(second), wanted], check=False, env=env)
    assert (done.returncode != 0) is bool(requires)
    show = [str(py), "-c", "import importlib.metadata as m; print(m.version('torch'))"]
    return subprocess.run(show, check=True, capture_output=True, text=True, env=env).stdout.strip()


def _task_flags() -> list[str]:
    """The task's flags, without --index-url: the test's local directory stands in for the index."""
    argv = _install_argv()
    return argv[argv.index("install") + 1 : argv.index("--index-url")]


def test_the_task_pins_the_index_from_the_role_default() -> None:
    argv = _install_argv()
    # #23757: not forced and with dependencies, so that pip has all of it on disk before it replaces anything.
    assert _task_flags() == ["--upgrade"]
    assert "torch=={{ _gpu_torch_pins.torch }}{{ _gpu_torch_label }}" in argv
    assert argv[argv.index("--index-url") + 1] == "{{ backend_torch_cuda_index_url }}"
    group_vars = yaml.safe_load((repo_root() / _GROUP_VARS).read_text(encoding="utf-8"))
    assert "https://download.pytorch.org/whl/cu132" in group_vars["backend_torch_cuda_index_url"]


def test_a_cpu_build_is_replaced(tmp_path: Path) -> None:
    assert _installed_after(tmp_path, _task_flags(), "2.14.1+cpu", "2.14.1+cu132") == "2.14.1+cu132"


def test_contrast_without_the_flags_pip_keeps_the_cpu_build(tmp_path: Path) -> None:
    assert _installed_after(tmp_path, [], "2.14.1+cpu", "2.14.1+cu132") == "2.14.1+cpu"


def test_a_cuda_build_already_installed_is_left_alone(tmp_path: Path) -> None:
    assert _installed_after(tmp_path, _task_flags(), "2.14.1+cu132", "2.14.1+cu132") == "2.14.1+cu132"


def test_a_build_with_a_higher_label_is_replaced_when_the_wanted_one_is_named(tmp_path: Path) -> None:
    wanted = "torch==2.14.1+cu130"
    assert _installed_after(tmp_path, _task_flags(), "2.14.1+cu132", "2.14.1+cu130", wanted) == "2.14.1+cu130"


def test_a_dependency_that_cannot_be_fetched_leaves_the_old_build(tmp_path: Path) -> None:
    wanted = "torch==2.14.1+cu132"  # as the task asks: the version with the index's label
    found = _installed_after(tmp_path, _task_flags(), "2.14.1+cpu", "2.14.1+cu132", wanted, requires="nvidia-stand-in")
    assert found == "2.14.1+cpu"


def test_a_build_from_the_earlier_index_is_replaced(tmp_path: Path) -> None:
    """A host set up from cu130 gets the matching build of the same version (#23757)."""
    assert _installed_after(tmp_path, _task_flags(), "2.14.1+cu130", "2.14.1+cu132") == "2.14.1+cu132"


def test_a_failed_install_retries_then_stops_naming_the_room_left() -> None:
    """#20082: `ignore_errors` only defers the failure to the task that names it."""
    tasks = provision_tasks()
    at = next(i for i, t in enumerate(tasks) if str(t.get("name", "")).startswith(_TASK))
    install, disk, stop = tasks[at], tasks[at + 1], tasks[at + 2]
    assert install["until"] == "_gpu_torch_install is succeeded" and install["retries"]
    assert "df -h" in str(disk) and disk["failed_when"] is False
    assert (
        stop["when"] == "_gpu_torch_forced is failed or _gpu_torch_install is failed"
        and "_gpu_torch_disk" in stop["ansible.builtin.fail"]["msg"]
    )
