# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23757: on a GPU host torch, torchvision, torchaudio and torchcodec come from the one CUDA index."""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_PACKAGES = ("torch", "torchvision", "torchaudio", "torchcodec")
_TASKS = "autobot-slm-backend/ansible/roles/backend/tasks/main.yml"


def _lines(relative: str) -> list[str]:
    text = (repo_root() / relative).read_text(encoding="utf-8")
    return [line.split("#")[0].strip() for line in text.splitlines() if line.split("#")[0].strip()]


def _task_names(tasks: list[dict]):
    for task in tasks:
        yield str(task.get("name", ""))
        for key in ("block", "rescue", "always"):
            yield from _task_names(task.get(key) or [])


def test_the_gpu_file_names_all_four() -> None:
    assert set(_PACKAGES) <= set(_lines("requirements-gpu-torch.txt"))


def test_all_four_are_pinned_once_in_the_shared_constraints() -> None:
    pinned = [line.split("==")[0] for line in _lines("constraints/shared.txt") if "==" in line]

    assert [pinned.count(name) for name in _PACKAGES] == [1, 1, 1, 1]


def test_the_cuda_install_runs_after_the_media_step() -> None:
    """So its ``--upgrade`` replaces whatever the media step took from the default index on this run."""
    names = list(_task_names(yaml.safe_load((repo_root() / _TASKS).read_text(encoding="utf-8"))))
    media = next(i for i, name in enumerate(names) if name.startswith("Backend | Install media libraries"))
    cuda = next(i for i, name in enumerate(names) if name.startswith("Backend | Install CUDA torch requirements"))

    assert media < cuda
