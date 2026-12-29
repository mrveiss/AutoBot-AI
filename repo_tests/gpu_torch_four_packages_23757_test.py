# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23757: on a GPU host torch, torchvision, torchaudio and torchcodec come from the one CUDA index."""

from __future__ import annotations

import shlex

import jinja2
import yaml
from repo_tests._paths import repo_root
from repo_tests.backend_role_tasks import provision_tasks

from tools.lint._comment_syntax import code_lines

_PACKAGES = ("torch", "torchvision", "torchaudio", "torchcodec")
_TASKS = "autobot-slm-backend/ansible/roles/backend/tasks/main.yml"


def _lines(relative: str) -> list[str]:
    text = (repo_root() / relative).read_text(encoding="utf-8")
    found = (line.text.strip() for line in code_lines(text, name=relative, strip_trailing=True))
    return [line for line in found if line]


def _unnamed(lines: list[str]) -> set[str]:
    return set(_PACKAGES) - set(lines)


def _pin_counts(lines: list[str]) -> list[int]:
    pinned = [line.split("==")[0] for line in lines if "==" in line]
    return [pinned.count(name) for name in _PACKAGES]


def _cuda_comes_last(names: list[str]) -> bool:
    """Whether the CUDA install runs after the step that can take torch from the default index."""
    media = next(i for i, name in enumerate(names) if name.startswith("Backend | Install media libraries"))
    return media < next(i for i, name in enumerate(names) if name.startswith("Backend | Install CUDA torch req"))


def _tasks(tasks: list[dict]):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _tasks(task.get(key) or [])


def _role_tasks(path: str = _TASKS) -> list[dict]:
    return list(_tasks(yaml.safe_load((repo_root() / path).read_text(encoding="utf-8"))))


def test_the_gpu_file_names_all_four() -> None:
    assert _unnamed(_lines("requirements-gpu-torch.txt")) == set()


def test_all_four_are_pinned_once_in_the_shared_constraints() -> None:
    assert _pin_counts(_lines("constraints/shared.txt")) == [1, 1, 1, 1]


def test_the_checks_tell_a_wrong_file_from_a_right_one() -> None:
    pins = [f"{name}==1.0" for name in _PACKAGES]
    steps = ["Backend | Install media libraries (x)", "Backend | Install CUDA torch requirements (y)"]

    assert _unnamed([*_PACKAGES, "numpy"]) == set() and _unnamed(list(_PACKAGES[:3])) == {"torchcodec"}
    assert _pin_counts([*pins, "torchmetrics>=1"]) == [1, 1, 1, 1] and _pin_counts([*pins, pins[0]]) == [2, 1, 1, 1]
    assert _cuda_comes_last(steps) and not _cuda_comes_last(steps[::-1])


def test_the_cuda_install_after_the_media_step_replaces_all_four_on_a_gpu_host() -> None:
    """So whatever the media step took from the default index on this run is replaced."""
    tasks = provision_tasks()
    names = [str(task.get("name", "")) for task in tasks]
    cuda = next(i for i, name in enumerate(names) if name.startswith("Backend | Install CUDA torch requirements"))
    argv = tasks[cuda]["ansible.builtin.command"]["argv"]

    assert _cuda_comes_last(names)
    # The file holding it is reached only through the block that runs on a GPU host that needs it.
    gated = [
        t
        for t in _role_tasks(_TASKS.replace("main.yml", "gpu_torch.yml"))
        if t.get("when") == "gpu_torch_needed | bool"
    ]
    assert len(gated) == 1 and "gpu_torch_install.yml" in str(gated[0]["block"])
    assert str(yaml.safe_load((repo_root() / _TASKS).read_text(encoding="utf-8"))).count("gpu_torch_install.yml") == 0
    decide = next(
        t for t in _role_tasks(_TASKS.replace("main.yml", "gpu_torch.yml")) if "Decide whether" in str(t.get("name"))
    )
    assert "backend_gpu_available | bool" in decide["ansible.builtin.set_fact"]["gpu_torch_needed"]
    assert set(_PACKAGES) <= set(_lines(argv[-1].rsplit("/filtered-", 1)[1]))
    assert "--upgrade" in argv


def test_the_filter_commands_keep_a_path_with_spaces_as_one_argument() -> None:
    env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)  # nosec B701  # a shell line
    env.filters["quote"] = lambda value: shlex.quote(str(value))
    facts = {"code_source_dir": "/srv/Auto Bot", "autobot": {"base_dir": "/srv/Auto Base"}}
    commands = [
        task["ansible.builtin.shell"]["cmd"]
        for path in (_TASKS, _TASKS.replace("main.yml", "gpu_torch.yml"), _TASKS.replace("/backend/", "/ai-stack/"))
        for task in _role_tasks(path)
        if "build-filtered-requirements.sh" in str(task.get("ansible.builtin.shell", ""))
    ]

    assert len(commands) == 6
    for command in commands:
        line = env.from_string(command).render(
            **facts, inventory_hostname="node", _req_run_id="1", ai_stack_requirements_rel="r.txt"
        )
        _bash, script, manifest, source, root, _redirect, _out = shlex.split(line)
        assert script == "/srv/Auto Bot/scripts/build-filtered-requirements.sh"
        assert manifest.startswith("/srv/Auto Bot/") and (source, root) == ("/srv/Auto Bot", "/srv/Auto Base")
