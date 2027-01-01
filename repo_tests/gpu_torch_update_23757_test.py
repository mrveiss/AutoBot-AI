# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23757: the builtin update brings an existing GPU node to one CUDA build, and a failed step keeps its venv."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess  # nosec B404  # runs this repository's own script and ansible-playbook
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests.backend_role_tasks import ROLE, load_role_tasks, provision_tasks

from testkit.ansible_tasks import walk_tasks

_ANSIBLE = "autobot-slm-backend/ansible"
_CHECK = repo_root() / ROLE / "files/check_gpu_torch_build.py"
_PINS = {"torch": "2.14.1", "torchvision": "0.29.2", "torchaudio": "2.11.1", "torchcodec": "1.0.0"}
_INDEX = "https://download.example/whl/cu132"
_PLAYBOOK = shutil.which("ansible-playbook")
_needs_ansible = pytest.mark.skipif(_PLAYBOOK is None, reason="ansible-playbook not installed")


def _answer(tmp_path: Path, versions: dict[str, str], index: str = _INDEX, broken: str = "", reason: str = "") -> str:
    """Run the check against stand-ins: metadata and an empty module each, with no site-packages in reach."""
    site = Path(tempfile.mkdtemp(dir=tmp_path))  # one per call: two versions of one package answer by directory order
    for name, version in versions.items():
        body = "raise OSError('a library is missing')\n" if name == broken else "class version:\n    cuda = '13.2'\n"
        (site / f"{name}.py").write_text(body, encoding="utf-8")
        info = site / f"{name}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n", encoding="utf-8")
    constraints = tmp_path / "shared.txt"
    constraints.write_text("".join(f"{n}=={v}  # pin\n" for n, v in _PINS.items()), encoding="utf-8")
    args = [sys.executable, "-S", str(_CHECK), str(constraints), index, str(tmp_path / "refused"), reason]
    args = args if reason else args[:-1]
    env = {**os.environ, "PYTHONPATH": str(site)}
    # Fixed arguments, no shell.
    done = subprocess.run(args, check=True, capture_output=True, text=True, env=env)  # nosec B603
    return done.stdout.strip()


def _built(cuda: str) -> dict[str, str]:
    return {name: f"{version}+{cuda}" for name, version in _PINS.items()}


@pytest.mark.parametrize("index", [_INDEX, _INDEX + "/", "https://mirror.example/simple"])
def test_one_fitting_build_is_left_alone(tmp_path: Path, index: str) -> None:
    assert _answer(tmp_path, _built("cu132"), index).startswith("fits: ")


@pytest.mark.parametrize(
    "versions",
    [
        {**_built("cu132"), "torch": "2.14.1+cu130"},
        _built("cu130"),
        {**_built("cu132"), "torchvision": "0.29.2"},
        {**_built("cu132"), "torch": "2.13.0+cu132"},
        {name: version for name, version in _built("cu132").items() if name != "torchcodec"},
    ],
    ids=["mixed", "another-cuda", "untagged", "pin-moved", "one-missing"],
)
def test_anything_else_is_named_as_differing(tmp_path: Path, versions: dict[str, str]) -> None:
    line = _answer(tmp_path, versions)

    assert line.startswith("differs: ")
    assert all(f"{name} {versions.get(name, 'not installed')}" in line for name in _PINS)


def test_a_broken_build_is_named_where_another_one_differs(tmp_path: Path) -> None:
    line = _answer(tmp_path, {**_built("cu132"), "torchvision": "0.29.2"}, broken="torch")

    assert line.startswith("differs: ") and "torch does not import (OSError" in line


@pytest.mark.parametrize("name", list(_PINS)[:3])
def test_metadata_without_a_working_import_does_not_fit(tmp_path: Path, name: str) -> None:
    line = _answer(tmp_path, _built("cu132"), broken=name)

    assert line.startswith("differs: ") and f"{name} does not import (OSError: a library is missing)" in line


def test_torchcodec_that_does_not_import_still_fits_and_says_where_to_look(tmp_path: Path) -> None:
    line = _answer(tmp_path, _built("cu132"), broken="torchcodec")

    assert line.startswith("fits: ") and "torchcodec does not import (OSError" in line and "FFmpeg" in line


def test_a_refused_build_is_named_until_another_one_is_wanted(tmp_path: Path) -> None:
    assert _answer(tmp_path, _built("cu130"), reason="Backend | Import torch: no\nlibrary") == ""

    assert "refused here on an earlier run (Backend | Import torch: no library)" in _answer(tmp_path, _built("cu130"))
    assert "refused here" not in _answer(tmp_path, _built("cu130"), "https://download.example/whl/cu140")
    assert "refused here" not in _answer(tmp_path, _built("cu132"))


def _play(tmp_path: Path, tasks: list[dict], facts: dict) -> str:
    """What ansible prints for *tasks* on this machine, with *facts* as extra variables."""
    file = tmp_path / "expressions.yml"
    file.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(file), "-e", json.dumps(facts)]
    # Fixed arguments, no shell.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603
    assert done.returncode == 0, done.stdout[-1500:]
    return done.stdout


def _holds(tmp_path: Path, condition: object, facts: dict) -> bool:
    """Whether a task with this ``when`` runs; ``failed_when`` reads a list the same way."""
    step = {"ansible.builtin.debug": {"msg": "HE{{ 'LD' }}"}, "when": condition}
    return "HELD" in _play(tmp_path, [step], facts)


@_needs_ansible
@pytest.mark.parametrize(
    ("before", "rc", "refused"),
    [
        ("torchcodec 1.0.0+cu132", 1, True),
        ("torchcodec 1.0.0+cu132", 0, False),
        ("torchcodec 1.0.0+cu132; torchcodec does not import (OSError: x)", 1, False),
        ("torchcodec 1.0.0+cu132; torchcodec does not import (OSError: x)", 0, False),
        ("torchcodec not installed", 1, False),
    ],
    ids=["worse", "same-working", "same-broken", "better", "new"],
)
def test_the_install_refuses_torchcodec_only_when_it_got_worse(
    tmp_path: Path, before: str, rc: int, refused: bool
) -> None:
    step = next(
        t
        for t in walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch_install.yml"))
        if t["name"] == "Backend | Import torchcodec from the new build (needs the system's FFmpeg libraries)"
    )
    facts = {"_gpu_torch_codec": {"rc": rc}, "_gpu_torch_before": {"stdout": before}}

    assert _holds(tmp_path, step["failed_when"], facts) is refused


@_needs_ansible
@pytest.mark.parametrize(("update", "needed"), [(True, "False"), (False, "True")], ids=["update", "role-run"])
def test_an_update_does_not_try_a_refused_build_again(tmp_path: Path, update: bool, needed: str) -> None:
    decide = next(
        t
        for t in walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml"))
        if t["name"].startswith("Backend | Decide whether")
    )
    tasks = [
        {"ansible.builtin.set_fact": {"gpu_torch_needed": decide["ansible.builtin.set_fact"]["gpu_torch_needed"]}},
        {"ansible.builtin.debug": {"msg": "NEEDED={{ gpu_torch_needed | bool }}"}},
    ]
    facts = {"backend_gpu_available": True, "_gpu_torch_venv": {"stat": {"exists": True}}, "gpu_torch_update": update}
    refused = {"stdout": "differs: torch 2.14.1+cu130; refused here on an earlier run (x)"}
    facts |= {"backend_vllm_enabled": False, "_gpu_torch_before": refused}

    assert f"NEEDED={needed}" in _play(tmp_path, tasks, facts)


@_needs_ansible
@pytest.mark.parametrize(
    ("error", "stops"),
    [("Backend | Import torchcodec from the new build: no", False), ("Backend | Name the failed install: no", True)],
    ids=["torchcodec-alone", "anything-else"],
)
def test_a_role_run_does_not_fail_for_torchcodec_alone(tmp_path: Path, error: str, stops: bool) -> None:
    stop = next(
        t for t in load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml") if t["name"].startswith("Backend | Stop this host")
    )
    facts = {"gpu_torch_error": error, "gpu_torch_update": False, "backend_code_dir": "/srv/b"}

    assert _holds(tmp_path, stop["when"], facts) is stops


def test_an_index_that_labels_nothing_is_not_installed_from_again(tmp_path: Path) -> None:
    assert _answer(tmp_path, dict(_PINS), "https://mirror.example/simple").startswith("fits: ")


def _install_step(register: str) -> dict:
    return next(
        t for t in walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch_install.yml")) if t.get("register") == register
    )


def test_one_unforced_command_names_all_four_and_only_the_step_before_it_forces() -> None:
    """The forced step replaces before dependencies are on disk; the one command after it does not. No uninstall."""
    block = next(t for t in load_role_tasks(f"{ROLE}/tasks/gpu_torch_install.yml") if "block" in t)["block"]
    words = [t["ansible.builtin.command"].get("argv", []) for t in block if "ansible.builtin.command" in t]
    pips = [argv for argv in words if any(word.endswith("/bin/pip") for word in argv)]

    assert not any("uninstall" in argv for argv in words)
    assert len(pips) == 2 and {"--force-reinstall", "--no-deps"} <= set(pips[0])
    assert not {"--force-reinstall", "--no-deps"} & set(pips[1])
    assert [word.partition("==")[0] for word in pips[1] if "==" in word] == list(_PINS)
    assert _install_step("_gpu_torch_install")["when"] == "_gpu_torch_forced is not failed"
    asked = [w[w.index("-c") + 1] for w in words if "-c" in w]
    assert asked[:2] == ["import torch, torchvision, torchaudio", "import torchcodec"]
    assert len(asked) == 3 and "check_gpu_torch_build.py" in asked[2]
    # A later run waits for a pip that outlived this one before it puts the venv back.
    assert all(argv[:5] == ["flock", "-w", "60", "{{ backend_code_dir }}", "timeout"] for argv in pips)


@_needs_ansible
@pytest.mark.parametrize(("line", "refused"), [("fits: torch 1", False), ("differs: torch 1", True), ("", True)])
def test_builds_that_do_not_fit_are_refused_while_the_venv_can_be_put_back(
    tmp_path: Path, line: str, refused: bool
) -> None:
    facts = {"_gpu_torch_fit": {"stdout": line}}

    assert _holds(tmp_path, _install_step("_gpu_torch_fit")["failed_when"], facts) is refused


@_needs_ansible
@pytest.mark.parametrize(
    ("error", "kept"),
    [("Import torch from it", True), ("See that the new builds fit together: x", True), ("Name the failed", False)],
)
def test_only_a_refused_build_is_remembered(tmp_path: Path, error: str, kept: bool) -> None:
    step = next(t for t in provision_tasks("gpu_torch.yml") if "Remember a build" in str(t.get("name")))

    assert _holds(tmp_path, step["when"], {"venv_install_error": f"Backend | {error}"}) is kept


@_needs_ansible
@pytest.mark.parametrize(
    ("index", "before", "forced"),
    [
        (_INDEX, "differs: torch 2.14.1+cpu", False),
        (_INDEX, "differs: torch 2.14.1+cu132; torch does not import (OSError: x)", True),
        (_INDEX, "differs: torch 2.14.1+cu132; torchvision does not import (OSError: x)", True),
        (_INDEX, "differs: torch 2.14.1+cu132; torchcodec does not import (OSError: x)", False),
        ("https://mirror.example/simple", "differs: torch 2.14.1+cpu", True),
    ],
    ids=["another-build", "torch-broken", "vision-broken", "codec-broken", "unlabelled-index"],
)
def test_the_four_are_forced_only_where_their_label_cannot_select_them(
    tmp_path: Path, index: str, before: str, forced: bool
) -> None:
    facts = {"backend_torch_cuda_index_url": index, "_gpu_torch_before": {"stdout": before}}

    assert _holds(tmp_path, _install_step("_gpu_torch_forced")["when"], facts) is forced


@_needs_ansible
@pytest.mark.parametrize(
    ("index", "label"), [(_INDEX + "/", "+cu132"), ("https://mirror.example/simple", "")], ids=["named", "unlabelled"]
)
def test_the_install_names_each_build_with_the_label_of_the_index(tmp_path: Path, index: str, label: str) -> None:
    facts_step = next(
        t
        for t in walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch_install.yml"))
        if t["name"].startswith("Backend | Name the exact CUDA torch builds")
    )
    words = [w for w in _install_step("_gpu_torch_install")["ansible.builtin.command"]["argv"] if "==" in w]
    (tmp_path / "constraints").mkdir()
    pins = "".join(f"{name}=={version}  # pin\n" for name, version in _PINS.items())
    (tmp_path / "constraints/shared.txt").write_text(pins + "torchmetrics>=1.9.0\n", encoding="utf-8")
    tasks = [
        {"ansible.builtin.set_fact": facts_step["ansible.builtin.set_fact"]},
        {"ansible.builtin.debug": {"msg": " ".join(words)}},
    ]
    group_vars = repo_root() / _ANSIBLE / "inventory/group_vars/all.yml"
    shared = yaml.safe_load(group_vars.read_text(encoding="utf-8"))["backend_torch_cuda_label"]
    facts = {
        "code_source_dir": str(tmp_path),
        "backend_torch_cuda_index_url": index,
        "backend_torch_cuda_label": shared,
    }

    expected = " ".join(f"{name}=={version}{label}" for name, version in _PINS.items())
    assert f'"{expected}"' in _play(tmp_path, tasks, facts)


@_needs_ansible
@pytest.mark.parametrize(("body", "imports"), [("exit 0", True), ("kill -SEGV $$", False)], ids=["imports", "killed"])
def test_a_failed_step_asks_the_venv_before_it_counts_as_importing(tmp_path: Path, body: str, imports: bool) -> None:
    step = next(t for t in load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml") if t["name"] == "Backend | GPU torch")
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    python.chmod(0o755)
    tasks = [
        {"ansible.builtin.set_fact": {"backend_venv_imports": True}},
        *step["rescue"][1:],  # the first reads the failure, which only a real rescue has
        {"ansible.builtin.debug": {"msg": "IMPORTS={{ backend_venv_imports | bool }}"}},
    ]
    facts = {"backend_code_dir": str(tmp_path), "backend_user": "nobody", "ansible_become": False}

    assert f"IMPORTS={imports}" in _play(tmp_path, tasks, facts)


@_needs_ansible
@pytest.mark.parametrize(
    ("earlier", "before", "imports"),
    [
        (True, "differs: torch 2.14.1+cu130; torch does not import (OSError: x)", False),
        (True, "differs: torch 2.14.1+cu130; torchvision does not import (OSError: x); vllm installed", False),
        (True, "differs: torch not installed, torchvision not installed", False),
        (True, "fits: torch 2.14.1+cu132; torchcodec does not import (OSError: x)", True),
        (True, "differs: torch 2.14.1+cu130; vllm installed", True),
        (None, None, True),
        (False, None, False),
        (False, "fits: torch 2.14.1+cu132", True),
    ],
    ids=["torch", "vision", "no-torch", "codec-alone", "imports", "not-asked", "recovery-stays", "asked-again"],
)
def test_the_venv_counts_as_importing_by_the_last_answer_there_is(
    tmp_path: Path, earlier: bool | None, before: str | None, imports: bool
) -> None:
    """Also where nothing is installed; without a GPU answer, what the recovery found is the last one."""
    steps = list(walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml")))
    count = next(t for t in steps if t["name"].startswith("Backend | Count a build that"))
    value = steps[0]["ansible.builtin.set_fact"]["backend_venv_imports"]
    tasks = [
        *([] if earlier is None else [{"ansible.builtin.set_fact": {"backend_venv_imports": earlier}}]),
        {"ansible.builtin.set_fact": {"backend_venv_imports": value}},
        {"ansible.builtin.set_fact": count["ansible.builtin.set_fact"], "when": count["when"]},
        {"ansible.builtin.debug": {"msg": "IMPORTS={{ backend_venv_imports | bool }}"}},
    ]
    facts = {"_gpu_torch_before": {"skipped": True} if before is None else {"stdout": before}}

    assert f"IMPORTS={imports}" in _play(tmp_path, tasks, facts)


@_needs_ansible
@pytest.mark.parametrize(("body", "imports"), [("exit 0", True), ("exit 1", False)], ids=["repaired", "still-broken"])
def test_a_repaired_venv_starts_the_backend_on_a_node_without_a_gpu(tmp_path: Path, body: str, imports: bool) -> None:
    """The dependency steps after the recovery can install torch, and the GPU check asks nothing there."""
    steps = list(walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml")))
    again = next(i for i, task in enumerate(steps) if task.get("register") == "_gpu_torch_again")
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    python.chmod(0o755)
    tasks = [
        {"ansible.builtin.set_fact": {"backend_venv_imports": False}},
        *steps[again : again + 2],
        {"ansible.builtin.debug": {"msg": "IMPORTS={{ backend_venv_imports | bool }}"}},
    ]
    facts = {"backend_code_dir": str(tmp_path), "backend_user": "nobody", "ansible_become": False}
    question = next(t for t in steps if t.get("register") == "_gpu_torch_still")["ansible.builtin.command"]

    assert steps[again]["ansible.builtin.command"] == question
    assert f"IMPORTS={imports}" in _play(tmp_path, tasks, facts | {"_gpu_torch_before": {"skipped": True}})


def test_vllm_in_the_venv_is_said_so_that_an_update_leaves_torch(tmp_path: Path) -> None:
    """The update may not know the ``backend_vllm_enabled`` switch; the venv does."""
    line = _answer(tmp_path, {**_built("cu130"), "vllm": "0.9.0"})
    decide = next(
        t
        for t in walk_tasks(load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml"))
        if t["name"].startswith("Backend | Decide whether")
    )

    assert line.startswith("differs: ") and line.endswith("; vllm installed")
    assert "'vllm installed' in _gpu_torch_before.stdout" in decide["ansible.builtin.set_fact"]["gpu_torch_needed"]


def _update_tasks() -> list[dict]:
    plays = load_role_tasks(f"{_ANSIBLE}/playbooks/update-all-nodes.yml")
    return [task for play in plays for task in walk_tasks(play.get("tasks"))]


def test_the_update_runs_the_role_file_before_it_restarts_the_backend() -> None:
    tasks = _update_tasks()
    names = [str(task.get("name", "")) for task in tasks]
    step = names.index("[PLAY 2] Backend | CUDA torch builds on a GPU node (#23757)")
    restart = names.index("[PLAY 2] Backend | Restart service")

    include = tasks[step]["ansible.builtin.include_role"]
    assert (include["name"], include["tasks_from"]) == ("backend", "gpu_torch")
    assert tasks[step]["vars"]["gpu_torch_update"] is True
    assert step < restart
    recover = names.index("[PLAY 2] Backend | Put back a venv an interrupted install left (#23757)")
    assert recover < names.index("[PLAY 2] Backend | Clear venv husks before pip (#17339)")
    # What was put back is asked at once, by the role's own question: a restart-only run asks nothing after it.
    ask, keep = tasks[recover + 1 : recover + 3]
    assert ask["tags"] == keep["tags"] == ["always"] and "backend_venv_put_back" in ask["when"]
    assert keep["ansible.builtin.set_fact"]["backend_venv_imports"] is False
    assert "_backend_venv_after_put_back.rc" in str(keep["when"])
    question = next(t for t in provision_tasks("gpu_torch.yml") if t.get("register") == "_gpu_torch_still")
    assert ask["ansible.builtin.command"]["argv"][1:] == question["ansible.builtin.command"]["argv"][1:]
    install = names.index("[PLAY 2] Backend | Install Python dependencies")
    assert recover < install < step
    # A venv put back lacks what was installed since its copy; a venv a failed put-back lost takes no pip step.
    assert "backend_venv_put_back" in str(tasks[install]["when"])
    for index in (install, step):
        assert "not backend_venv_blocked" in str(tasks[index]["when"])
    assert any("'gpu_torch_report'" in str(task.get("debug")) for task in tasks)


def test_a_venv_that_was_not_put_back_is_left_alone_and_not_health_checked() -> None:
    tasks = _update_tasks()
    names = [str(task.get("name", "")) for task in tasks]
    recover = names.index("[PLAY 2] Backend | Put back a venv an interrupted install left (#23757)")

    # Every run that can restart recovers first, `--tags restart` and `--skip-tags deps` among them.
    assert tasks[recover]["tags"] == ["always"] and recover < names.index("[PLAY 2] Backend | Deploy autobot-backend")
    # A backend that keeps running its old process also keeps its database: no migration without the restart.
    plays = load_role_tasks(f"{_ANSIBLE}/playbooks/update-all-nodes.yml")
    (may_restart,) = [p["vars"]["backend_may_restart"] for p in plays if "backend_may_restart" in (p.get("vars") or {})]
    assert "not backend_venv_blocked | bool" in may_restart
    assert "backend_venv_imports | default(true) | bool" in may_restart
    for name in (
        "Database migration sequence",
        "Provision access control enforcement mode",
        "Restart service",
        "Restart celery workers",
        "Wait for API to be ready",
        "Check the re-aligned internal key works, and report",
    ):
        step = next(t for t in tasks if str(t.get("name", "")).startswith(f"[PLAY 2] Backend | {name}"))
        assert "backend_may_restart | bool" in str(step["when"])


def test_a_provision_recovers_first_and_starts_nothing_without_an_interpreter() -> None:
    top = load_role_tasks(f"{ROLE}/tasks/main.yml")
    names = [str(task.get("name", "")) for task in top]
    recover = names.index("Backend | Put back a venv an interrupted install left (#23757)")
    guard = next(t for t in walk_tasks(top) if str(t.get("name", "")).startswith("Backend | Always-restart guard"))

    assert recover < names.index("Backend | Create per-role service account")
    assert top[recover + 1]["ansible.builtin.assert"]["that"] == "venv_recover_error | length == 0"
    assert guard["when"] == "_backend_interpreter.stat.exists | default(true)"


@pytest.mark.skipif(sys.platform == "win32", reason="hard links with cp")
def test_pip_replaces_files_and_so_leaves_the_hard_linked_copy_as_it_was(tmp_path: Path) -> None:
    """The copy is only a copy while pip unlinks before it writes; a tool writing in place would change both."""

    def wheel(version: str) -> Path:
        path, info = tmp_path / f"kept-{version}-py3-none-any.whl", f"kept-{version}.dist-info"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("kept.py", f"VERSION = '{version}'\n")
            archive.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: kept\nVersion: {version}\n")
            archive.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            archive.writestr(f"{info}/RECORD", f"kept.py,,\n{info}/METADATA,,\n{info}/WHEEL,,\n{info}/RECORD,,\n")
        return path

    def run(*args: str) -> None:
        subprocess.run(args, check=True, capture_output=True, timeout=120)  # nosec B603  # fixed arguments, no shell

    venv = tmp_path / "venv"
    run(sys.executable, "-m", "venv", str(venv))
    install = [str(venv / "bin/python"), "-m", "pip", "install", "--no-index", "--upgrade"]
    run(*install, str(wheel("1")))
    run("cp", "-a", "--link", str(venv), f"{venv}.previous")
    run(*install, str(wheel("2")))

    kept = f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages/kept.py"
    assert Path(f"{venv}.previous", kept).read_text(encoding="utf-8") == "VERSION = '1'\n"
    assert "'2'" in (venv / kept).read_text(encoding="utf-8")


def test_the_step_exists_once_and_restarts_nothing() -> None:
    main = str(load_role_tasks(f"{ROLE}/tasks/main.yml"))
    step = provision_tasks("gpu_torch.yml")

    assert "requirements-gpu-torch.txt" not in main and "requirements-gpu-torch.txt" in str(step)
    assert not [t for t in step if {"notify", "ansible.builtin.systemd", "ansible.builtin.service"} & set(t)]


def test_nothing_is_fetched_unless_the_install_is_needed() -> None:
    top = load_role_tasks(f"{ROLE}/tasks/gpu_torch.yml")
    block = next(t for t in walk_tasks(top) if t["name"] == "Backend | Install the CUDA torch builds")

    assert block["when"] == "gpu_torch_needed | bool"
    outside = [t for t in walk_tasks(top) if t not in list(walk_tasks([block]))]
    assert not any("requirements-gpu-torch" in str(t) for t in outside if "block" not in t)


@_needs_ansible
@pytest.mark.parametrize(
    ("fails", "imports"),
    [(True, True), (False, True), (True, False)],
    ids=["install-fails", "install-works", "the-venv-put-back-does-not-import"],
)
def test_a_failed_install_puts_the_venv_back_and_the_play_goes_on(tmp_path: Path, fails: bool, imports: bool) -> None:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text(f"#!/bin/sh\nexit {0 if imports else 1}\n", encoding="utf-8")
    (venv / "bin/python").chmod(0o755)
    (venv / "package").write_text("before", encoding="utf-8")
    # As pip does it: the file is replaced, never written into, so the hard-linked copy keeps the old one.
    steps = [{"name": "replace", "ansible.builtin.shell": f"rm {venv}/package && echo after > {venv}/package"}]
    if fails:
        steps.append({"name": "break", "ansible.builtin.command": "false"})
    install = tmp_path / "install.yml"
    install.write_text(yaml.safe_dump(steps), encoding="utf-8")
    shared = repo_root() / _ANSIBLE / "roles/_shared/tasks/venv_install_with_rollback.yml"
    said = "SAID={{ venv_install_error | length > 0 }} {{ venv_imports }}"
    play = [
        {
            "hosts": "localhost",
            "gather_facts": False,
            "any_errors_fatal": True,
            "tasks": [
                {"ansible.builtin.include_tasks": str(shared)},
                {"ansible.builtin.debug": {"msg": said}},
            ],
        }
    ]
    file = tmp_path / "play.yml"
    file.write_text(yaml.safe_dump(play), encoding="utf-8")
    extra = {
        "venv_path": str(venv),
        "venv_user": "nobody",
        "venv_import_check": "import torch",
        "venv_install_tasks": str(install),
        "ansible_become": False,
    }
    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(file), "-e", json.dumps(extra)]
    # Fixed arguments, no shell.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert done.returncode == 0, done.stdout[-1500:]
    assert f"SAID={fails} {imports}" in done.stdout
    assert (venv / "package").read_text(encoding="utf-8").strip() == ("before" if fails else "after")
    assert sorted(name for name in os.listdir(tmp_path) if name.startswith("venv")) == ["venv"]


def _venv_at(path: Path, mark: str) -> None:
    path.mkdir()
    (path / "package").write_text(mark, encoding="utf-8")


@_needs_ansible
@pytest.mark.parametrize(
    "state",
    [
        {"venv": "half installed", "venv.previous": "before"},
        {"venv.previous": "before", "venv.discard": "half installed"},
        {"venv": "before", "venv.discard": "half removed"},
        {"venv": "before", "venv.copying": "partial"},
    ],
    ids=["cut-off-during-install", "cut-off-between-the-moves", "leftover-discard", "partial-copy"],
)
def test_every_interrupted_state_ends_with_the_venv_that_worked(tmp_path: Path, state: dict[str, str]) -> None:
    for name, mark in state.items():
        _venv_at(tmp_path / name, mark)
    shared = repo_root() / _ANSIBLE / "roles/_shared/tasks/venv_recover_interrupted.yml"
    said = "SAID=[{{ venv_recover_error }}] BACK={{ venv_put_back_paths | default([]) | length }}"
    tasks = [{"ansible.builtin.include_tasks": str(shared)}, {"ansible.builtin.debug": {"msg": said}}]
    file = tmp_path / "play.yml"
    file.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    extra = {"venv_path": str(tmp_path / "venv"), "ansible_become": False}

    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(file), "-e", json.dumps(extra)]
    # Fixed arguments, no shell.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert done.returncode == 0, done.stdout[-1500:]
    assert f"SAID=[] BACK={int('venv.previous' in state)}" in done.stdout
    assert (tmp_path / "venv/package").read_text(encoding="utf-8") == "before"
    assert sorted(name for name in os.listdir(tmp_path) if name.startswith("venv")) == ["venv"]


@_needs_ansible
def test_nothing_is_put_back_while_an_earlier_install_still_runs(tmp_path: Path) -> None:
    _venv_at(tmp_path / "venv", "half installed")
    _venv_at(tmp_path / "venv.previous", "before")
    shared = repo_root() / _ANSIBLE / "roles/_shared/tasks/venv_recover_interrupted.yml"
    said = "BLOCKED={{ venv_unrecovered_paths | default([]) | length }}"
    tasks = [{"ansible.builtin.include_tasks": str(shared)}, {"ansible.builtin.debug": {"msg": said}}]
    facts = {"venv_path": str(tmp_path / "venv"), "ansible_become": False, "venv_lock_wait": 1}

    folder = os.open(tmp_path, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        assert "BLOCKED=1" in _play(tmp_path, tasks, facts)
        assert (tmp_path / "venv/package").read_text(encoding="utf-8") == "half installed"
    finally:
        os.close(folder)  # the install ends
    assert "BLOCKED=0" in _play(tmp_path, tasks, facts)
    assert (tmp_path / "venv/package").read_text(encoding="utf-8") == "before"


def test_a_provision_clears_the_update_copies_only_once_the_venv_imports() -> None:
    """A copy left by an interrupted update would otherwise come back over a later, working venv."""
    shared = repo_root() / _ANSIBLE / "roles/_shared/tasks/venv_clear_copies.yml"
    look, clear, retire, remove = yaml.safe_load(shared.read_text(encoding="utf-8"))
    main = (repo_root() / _ANSIBLE / "roles/backend/tasks/main.yml").read_text(encoding="utf-8")

    assert look["failed_when"] is False and look["register"] == "_venv_provisioned"
    assert {t["when"] for t in (clear, retire, remove)} == {"_venv_provisioned.rc | default(1) == 0"}
    # .previous is renamed away before anything is removed from it: a half-removed one would be put back.
    assert clear["loop"] == ["copying", "discard"]
    assert retire["ansible.builtin.command"]["argv"] == ["mv", "{{ venv_path }}.previous", "{{ venv_path }}.discard"]
    assert remove["ansible.builtin.file"]["path"] == "{{ venv_path }}.discard"
    assert main.index("venv_clear_copies.yml") > main.rindex("ansible.builtin.pip:")
