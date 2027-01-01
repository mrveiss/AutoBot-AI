# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19930, #13766: the TTS role installs the pinned torch, built for the node, and refuses a bare one."""

from __future__ import annotations

import fcntl
import os
import re
import subprocess  # nosec B404  # runs the role's own commands on a temporary folder
import sys
from pathlib import Path

import jinja2
import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests.gpu_torch_replaces_cpu_build_19805_test import _installed_after

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_PACKAGES = _ANSIBLE / "roles" / "tts-worker" / "tasks" / "packages.yml"
_UPDATE = _ANSIBLE / "playbooks" / "update-all-nodes.yml"


def _task_file(name: str) -> list[dict]:
    return yaml.safe_load((_PACKAGES.parent / name).read_text(encoding="utf-8"))


def _shared(name: str) -> list[dict]:
    return yaml.safe_load((_ANSIBLE / "roles" / "_shared" / "tasks" / name).read_text(encoding="utf-8"))


def _all_tasks(tasks: list[dict]) -> list[dict]:
    """*tasks*, and the tasks inside their ``block`` and ``rescue``."""
    inner = [t for task in tasks for key in ("block", "rescue", "always") for t in task.get(key, [])]
    return tasks + (_all_tasks(inner) if inner else [])


def _task(prefix: str) -> dict:
    tasks = _all_tasks(_task_file(_PACKAGES.name) + _task_file("torch_versions.yml"))
    found = [t for t in tasks if str(t.get("name", "")).startswith(prefix)]
    assert len(found) == 1, f"expected one task starting {prefix!r}, found {len(found)}"
    return found[0]


def _pin_read_from(constraints: str) -> str:
    """What the role's own pattern takes from *constraints*; empty when it takes nothing."""
    expression = _task("TTS Worker | Read the pinned torch from")["ansible.builtin.set_fact"]["_tts_torch_pin"]
    pattern = re.search(r"regex_search\('([^']+)'", expression).group(1)
    match = re.search(pattern, constraints, re.MULTILINE)
    return match.group(0) if match else ""


def _bool(value: object) -> bool:
    """Ansible's ``bool`` filter for the values these expressions meet; jinja has none of its own."""
    return str(value).lower() in ("true", "yes", "1")


def _value(expression: str, **facts: object) -> object:
    env = jinja2.Environment(autoescape=True)
    env.filters["bool"] = _bool
    return env.compile_expression(expression.strip().removeprefix("{{").removesuffix("}}"))(**facts)


_FACTS = {
    "tts_install_dir": "/worker",
    "tts_pip_torch_cuda_timeout": 1800,
    "tts_pip_timeout": 600,
    "venv_lock_wait": 60,
    "autobot": {"base_dir": "/base"},
    "backend_torch_cuda_index_url": "CUDA",
    "backend_torch_cuda_label": "",
    "tts_torch_cpu_index_url": "CPU",
    "_tts_torch_pin": "torch==2.14.1",
}


def _defaults() -> dict:
    return yaml.safe_load((_PACKAGES.parents[1] / "defaults" / "main.yml").read_text(encoding="utf-8"))


def _argv(prefix: str, **facts: object) -> list[str]:
    """The command line the task runs, as ansible renders it from these facts."""
    return _value(_task(prefix)["ansible.builtin.command"]["argv"], **{**_FACTS, **facts})


def _chooses_cuda(tts_has_gpu: str, **facts: object) -> bool:
    expression = _task("TTS Worker | Choose the torch build")["ansible.builtin.set_fact"]["_tts_torch_cuda"]
    return _value(expression, tts_has_gpu=tts_has_gpu, **facts)


@pytest.mark.parametrize(
    ("setting", "probe", "cuda"),
    [
        ("auto", {"rc": 0, "stdout": "NVIDIA RTX"}, True),
        ("auto", {"rc": 0, "stdout": ""}, False),
        ("auto", {"rc": 127, "stdout": ""}, False),
        ("false", {"rc": 0, "stdout": "NVIDIA RTX"}, False),
        ("true", {"rc": 127, "stdout": ""}, True),
    ],
    ids=["card", "no-name", "no-tool", "switched-off", "switched-on"],
)
def test_only_a_node_with_a_usable_card_gets_the_cuda_build(setting: str, probe: dict, cuda: bool) -> None:
    assert _chooses_cuda(setting, nvidia_smi_probe=probe) is cuda


@pytest.mark.parametrize(("cuda", "index"), [(True, "CUDA"), (False, "CPU")])
def test_the_install_takes_the_pin_from_the_index_for_the_node(cuda: bool, index: str) -> None:
    argv = _argv("TTS Worker | Install torch from the index", _tts_torch_cuda=cuda)

    assert argv[argv.index("--index-url") + 1] == index
    assert argv[argv.index("install") + 1] == "--upgrade" and argv[-1] == "torch==2.14.1"


@pytest.mark.parametrize(("cuda", "wanted"), [(True, "torch==2.14.1+cu130"), (False, "torch==2.14.1")])
def test_the_install_names_the_label_of_the_cuda_index_and_only_there(cuda: bool, wanted: str) -> None:
    argv = _argv("TTS Worker | Install torch from the index", _tts_torch_cuda=cuda, backend_torch_cuda_label="+cu130")

    assert argv[-1] == wanted


def test_the_pin_is_the_shared_constraint() -> None:
    constraints = (repo_root() / "constraints" / "shared.txt").read_text(encoding="utf-8")

    pin = _pin_read_from(constraints)

    assert pin.startswith("torch==") and pin in constraints.splitlines()


def test_a_bare_requirement_is_not_a_pin() -> None:
    assert _pin_read_from("torch\ntorchvision==0.29.2\n") == ""
    assert _task("TTS Worker | The torch version must be pinned")["ansible.builtin.assert"]["that"] == (
        "_tts_torch_pin.startswith('torch==')"
    )


def _flags(prefix: str) -> list[str]:
    """The pip flags of the task, minus the index: the test's local folder stands in for it."""
    argv = _argv(prefix, _tts_torch_cuda=False)
    return argv[argv.index("install") + 1 : argv.index("--index-url")]


def test_the_upgrade_moves_a_cpu_build_to_the_cuda_one(tmp_path: Path) -> None:
    flags = _flags("TTS Worker | Install torch from the index")

    assert _installed_after(tmp_path, flags, "2.14.1+cpu", "2.14.1+cu132") == "2.14.1+cu132"


def test_a_cuda_build_on_a_node_with_no_card_is_replaced(tmp_path: Path) -> None:
    """``--upgrade`` alone keeps it; the replace task's flags do not."""
    kept, replaced = tmp_path / "kept", tmp_path / "replaced"
    kept.mkdir()
    replaced.mkdir()

    upgraded = _installed_after(kept, _flags("TTS Worker | Install torch from"), "2.14.1+cu132", "2.14.1+cpu")
    forced = _installed_after(replaced, _flags("TTS Worker | Replace a CUDA build"), "2.14.1+cu132", "2.14.1+cpu")

    assert (upgraded, forced) == ("2.14.1+cu132", "2.14.1+cpu")


@pytest.mark.parametrize(
    ("cuda", "installed", "replaced"),
    [
        (False, "2.14.1+cu132", True),
        (False, "2.14.1+cpu", False),
        (False, "2.14.1", False),
        (True, "2.14.1+cu132", False),
    ],
)
def test_only_that_case_is_reinstalled_so_a_second_run_changes_nothing(
    cuda: bool, installed: str, replaced: bool
) -> None:
    conditions = _task("TTS Worker | Replace a CUDA build")["when"][1:]
    facts = {"_tts_torch_cuda": cuda, "_tts_torch_build": {"stdout": installed}}

    assert all(_value(condition, **facts) for condition in conditions) is replaced


@pytest.mark.parametrize(
    ("cuda", "installed", "passes"),
    [(True, "2.14.1+cu132 True", True), (True, "2.14.1+cpu False", False), (False, "2.14.1+cu132 False", False)],
)
def test_a_build_that_does_not_match_the_node_fails_the_run(cuda: bool, installed: str, passes: bool) -> None:
    check = _task("TTS Worker | The installed torch build must match")["ansible.builtin.assert"]["that"]

    assert _value(check, _tts_torch_cuda=cuda, _tts_torch_build_after={"stdout": installed}) is passes


def _fits(cuda: bool, installed: str, rc: int = 0, label: str = "+cu132") -> bool:
    expression = _task("TTS Worker | Decide whether the installed torch")["ansible.builtin.set_fact"]
    before = {"rc": rc, "stdout": installed}
    facts = {"_tts_torch_pin": "torch==2.14.1", "_tts_torch_cuda": cuda, "backend_torch_cuda_label": label}
    return _value(expression["_tts_torch_fits"], _tts_torch_before=before, **facts)


@pytest.mark.parametrize(
    ("cuda", "installed", "rc", "fits"),
    [
        (True, "2.14.1+cu132", 0, True),
        (False, "2.14.1+cpu", 0, True),
        (False, "2.14.1", 0, True),
        (True, "2.14.1+cpu", 0, False),
        (True, "2.14.1", 0, False),
        (False, "2.14.1+cu132", 0, False),
        (True, "2.13.0+cu132", 0, False),
        (False, "", 1, False),
    ],
)
def test_a_build_that_already_fits_is_not_downloaded_again(cuda: bool, installed: str, rc: int, fits: bool) -> None:
    assert _fits(cuda, installed, rc) is fits
    for prefix in ("TTS Worker | Install torch from the index", "TTS Worker | Require enough free disk space"):
        assert "not (_tts_torch_fits | bool)" in str(_task(prefix)["when"])


@pytest.mark.parametrize(
    ("label", "installed", "fits"),
    [("+cu130", "2.14.1+cu132", False), ("+cu130", "2.14.1+cu130", True), ("", "2.14.1+cu126", True)],
    ids=["index-moved", "as-the-index", "index-names-none"],
)
def test_a_build_for_another_cuda_release_than_the_index_does_not_fit(label: str, installed: str, fits: bool) -> None:
    assert _fits(True, installed, label=label) is fits


@pytest.mark.parametrize(
    ("cuda", "free", "passes"), [(True, "10240", True), (True, "10239", False), (False, "2048", True)]
)
def test_the_disk_is_checked_before_the_download_and_keeps_the_working_torch(
    cuda: bool, free: str, passes: bool
) -> None:
    check = _task("TTS Worker | Require enough free disk space")["ansible.builtin.assert"]["that"]
    defaults = yaml.safe_load((_PACKAGES.parents[1] / "defaults" / "main.yml").read_text(encoding="utf-8"))
    facts = {name: defaults[name] for name in ("tts_torch_cuda_free_mb", "tts_torch_cpu_free_mb")}
    names = [t["name"] for t in _task("TTS Worker | Put the torch build for this node")["block"]]

    assert _value(check, _tts_torch_free_mb={"stdout": free}, _tts_torch_cuda=cuda, **facts) is passes
    assert names.index("TTS Worker | Require enough free disk space for the torch download (#19930)") < names.index(
        "TTS Worker | Install torch from the index for this node"
    )


def test_a_kept_torch_of_another_version_is_not_replaced_by_the_speech_library() -> None:
    assert _task("TTS Worker | Install pocket-tts")["when"][-1] == "tts_torch_pin_held | bool"
    held, pin = _defaults()["tts_torch_pin_held"], "torch==2.14.1"

    assert _value(held) is True  # nothing was kept
    assert _value(held, _tts_torch_kept={"stdout": "2.14.1+cu132"}, _tts_torch_pin=pin) is True
    assert _value(held, _tts_torch_kept={"stdout": "2.13.0+cpu"}, _tts_torch_pin=pin) is False


def test_the_watermark_packages_are_not_installed_beside_a_kept_torch_and_the_run_says_so() -> None:
    tasks = {task["name"]: task for task in _task_file("watermark_packages.yml")}
    install = tasks["TTS Worker | Install the watermark packages with pip's temporary folder beside the venv"]
    said = tasks["TTS Worker | Say that the watermark packages are left out beside a kept torch"]

    assert install["when"] == ["tts_watermark_enabled | bool", "tts_torch_pin_held | bool"]
    assert said["when"] == ["tts_watermark_enabled | bool", "not tts_torch_pin_held | bool"]
    assert "not started or restarted" in said["ansible.builtin.debug"]["msg"]


@pytest.mark.parametrize(
    ("installed", "installs"),
    [("2.14.1+cu132", True), ("2.14.1+cpu", True), ("2.14.1", True), ("2.13.0+cu132", False), ("", False)],
    ids=["pinned-cuda", "pinned-cpu", "pinned-bare", "other-version", "no-torch"],
)
def test_the_settings_apply_installs_only_beside_the_pinned_torch(installed: str, installs: bool) -> None:
    read, check = _task_file("require_pinned_torch.yml")
    held = _defaults()["tts_torch_pin_held"]
    kept = {"stdout": installed}  # what the task's `vars` hands the default

    assert read["ansible.builtin.include_tasks"]["file"] == "torch_versions.yml"
    assert check["vars"] == {"_tts_torch_kept": "{{ _tts_torch_before }}"}
    asked = [condition.split(" |")[0] for condition in check["ansible.builtin.assert"]["that"]]
    assert asked == ["_tts_torch_before.stdout", "_tts_torch_pin", "tts_torch_pin_held"]
    assert _value(held, _tts_torch_kept=kept, _tts_torch_pin="torch==2.14.1") is installs
    assert "failed_when" not in check and "ignore_errors" not in check


def test_the_apply_asks_before_it_installs_and_before_it_renders_the_switch() -> None:
    names = [task["name"] for task in _task_file("watermark_packages.yml")]
    tasks = dict(zip(names, _task_file("watermark_packages.yml")))
    asked = "TTS Worker | Require the pinned torch in the venv (#24399)"
    playbook = (_ANSIBLE / "playbooks" / "update-tts-worker-config.yml").read_text(encoding="utf-8")

    assert tasks[asked]["when"] == ["tts_watermark_enabled | bool", "_tts_torch_pin is not defined"]
    assert tasks[asked]["ansible.builtin.include_tasks"]["file"] == "require_pinned_torch.yml"
    assert names.index("TTS Worker | The worker venv must exist before installing (#23316)") < names.index(asked)
    assert names.index(asked) < names.index(
        "TTS Worker | Install the watermark packages with pip's temporary folder beside the venv"
    )
    # A failed host runs no later task: the switch is rendered only after the packages step.
    assert playbook.index("tasks_from: watermark_packages") < playbook.index("tasks_from: code_only")
    assert "ignore_errors" not in playbook


def test_the_page_looks_for_the_marker_the_role_prints() -> None:
    page = (repo_root() / "autobot-slm-frontend/src/views/settings/admin/TtsWorkerSettings.vue").read_text("utf-8")
    message = _task_file("require_pinned_torch.yml")[1]["ansible.builtin.assert"]["fail_msg"]

    assert "TTS_TORCH_NOT_PINNED[{{ inventory_hostname }}]" in message and r"TTS_TORCH_NOT_PINNED\[([^\]]+)\]" in page


def test_the_update_runs_the_same_package_tasks_as_an_install_before_the_restart() -> None:
    text = _UPDATE.read_text(encoding="utf-8")

    for name in ("main.yml", "packages_install.yml"):
        included = [task.get("ansible.builtin.include_tasks") for task in _all_tasks(_task_file(name))]
        assert [i for i in included if isinstance(i, dict) and i["file"] == "packages.yml"], name
    (beside,) = [t for t in _task_file("main.yml") if t.get("args") and "watermark_packages" in str(t)]
    assert "deps" in beside["tags"]  # left out with packages.yml, which reads the torch they go beside
    assert text.index("tasks_from: packages_update") < text.index("[PLAY 2] TTS | Restart service")
    assert "tts_packages_report" in text


def test_a_failed_package_step_is_reported_and_does_not_fail_the_update() -> None:
    report = _update_task("TTS Worker | Report what the update did")["ansible.builtin.set_fact"]
    rescued = [task for block in _all_tasks(_task_file("packages_update.yml")) for task in block.get("rescue", [])]

    assert "venv_install_error" in report["tts_packages_report"] and "FAILED" in report["tts_packages_report"]
    assert report["tts_venv_imports"] == "{{ venv_imports }}"
    assert not [task for task in rescued if "ansible.builtin.fail" in task]
    assert "tts_venv_imports" in rescued[-1]["ansible.builtin.set_fact"]


def _update_task(prefix: str) -> dict:
    found = [t for t in _all_tasks(_task_file("packages_update.yml")) if t["name"].startswith(prefix)]
    assert len(found) == 1, f"expected one task starting {prefix!r}, found {len(found)}"
    return found[0]


@pytest.mark.parametrize(("answer", "installs"), [({"rc": 0}, False), ({"rc": 1}, True), ({"skipped": True}, True)])
def test_the_index_is_contacted_only_when_something_has_to_be_installed(answer: dict, installs: bool) -> None:
    """A host that cannot reach the index and needs nothing must not report a failure."""
    constrained = _task("TTS Worker | Install the packages constrained")
    speech = _task("TTS Worker | Install pocket-tts")

    assert _value(constrained["when"], _tts_dry_run=answer) is installs
    assert _value(speech["when"][0], _tts_dry_run=answer) is installs


def test_the_question_names_exactly_what_the_install_names_and_uses_no_index() -> None:
    lists = {name: _defaults()[name] for name in ("tts_constrained_python_packages", "tts_speech_python_packages")}
    manifest = {"audioseal": "audioseal", "huggingface_hub": "huggingface_hub"}
    facts = {**lists, "_tts_manifest_requirements": manifest, "tts_watermark_enabled": False}

    asked = _argv("TTS Worker | Ask whether anything else has to be installed", **facts)
    installed = [
        _argv("TTS Worker | Install the packages constrained", **facts),
        _argv("TTS Worker | Install pocket-tts", **facts),
    ]

    assert "--dry-run" in asked and "--no-index" in asked
    names = [name for argv in installed for name in argv[argv.index("-c") + 2 :]]
    assert asked[asked.index("-c") + 2 :] == names
    assert "--upgrade" in installed[0] and "--upgrade" not in installed[1]
    assert "tts_packages_update" in _task("TTS Worker | Ask whether anything else")["when"][0]


def test_the_install_runs_inside_the_shared_put_back_and_fails_it_when_the_worker_cannot_import() -> None:
    step = _update_task("TTS Worker | Install, and put the venv back")
    install = _task_file("packages_install.yml")
    names = [task["name"] for task in install]

    assert step["ansible.builtin.include_tasks"]["file"].endswith("venv_install_with_rollback.yml")
    assert step["vars"]["venv_install_tasks"] == "{{ role_path }}/tasks/packages_install.yml"
    assert step["vars"]["venv_import_check"] == "{{ tts_worker_import_check }}"
    check = install[names.index("TTS Worker | Import torch and the speech library")]
    assert check is install[-1] and "failed_when" not in check
    assert check["ansible.builtin.command"]["argv"][-1] == "{{ tts_worker_import_check }}"
    assert "TTS Worker | A torch that could not be installed counts as a failed update" in names


def test_the_shared_tasks_copy_first_and_put_back_by_renaming() -> None:
    """A removal cut off midway must never leave a half-deleted venv where the venv belongs."""
    tasks = _all_tasks(_shared("venv_install_with_rollback.yml"))
    names = [task["name"] for task in tasks]
    order = [
        names.index(name)
        for name in (
            "Venv | Name the finished copy",
            "Venv | Run the install tasks",
            "Venv | Put the previous venv back",
        )
    ]
    back = [task["name"] for task in _shared("venv_put_back.yml")]

    assert "--link" in tasks[names.index("Venv | Keep a copy of the venv as it is")]["ansible.builtin.command"]["argv"]
    assert order == sorted(order)
    assert back.index("Venv | Set the changed venv aside") < back.index("Venv | Put the copy in its place")
    assert back.index("Venv | Put the copy in its place") < back.index("Venv | Remove the venv set aside")


def test_the_update_restarts_only_a_worker_that_can_import_and_only_once() -> None:
    handlers = yaml.safe_load((_PACKAGES.parents[1] / "handlers" / "main.yml").read_text(encoding="utf-8"))
    handler = next(h for h in handlers if h["name"] == "restart tts-worker")

    condition = handler["when"][1]
    assert _value(condition, tts_update_restarts=True) is False  # `--skip-tags deps` too: no package step ran
    assert _value(condition, tts_update_restarts=True, ansible_run_tags=["tts"]) is False
    assert _value(condition, tts_update_restarts=True, ansible_run_tags=["deps"]) is True
    assert _value(condition, tts_update_restarts=True, ansible_skip_tags=["restart"]) is True
    assert _value(condition) is True
    deployed = handler["when"][2]
    assert _value(deployed, tts_worker_installed=False) is False  # the role, no worker: no unit to restart
    assert _value(deployed) is True
    assert handler["when"][3] == "tts_worker_can_start | default(false) | bool"


@pytest.mark.parametrize(("can", "starts"), [(True, True), (False, False)], ids=["imports", "does-not-import"])
def test_a_role_run_starts_only_a_worker_that_can_import(can: bool, starts: bool) -> None:
    tasks = yaml.safe_load((_PACKAGES.parent / "main.yml").read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in tasks}
    start = by_name["TTS Worker | Enable and start service"]

    assert start["ansible.builtin.systemd"]["state"] == "started"
    assert bool(_value(start["when"], tts_worker_can_start=can)) is starts
    assert "state" not in by_name["TTS Worker | Enable the service"]["ansible.builtin.systemd"]


def test_a_node_without_speech_is_told_so_and_raises_no_warning() -> None:
    missing = _update_task("TTS Worker | Say that there is no venv")["ansible.builtin.set_fact"]
    update = _UPDATE.read_text(encoding="utf-8")
    title = next(line for line in update.splitlines() if "Fleet Update Complete" in line)

    # The title reads tts_venv_imports and the failed put-backs; a node without a venv sets neither.
    assert "tts_venv_imports" not in missing
    assert "not installed" in missing["tts_packages_report"] and "tts-worker role" in missing["tts_packages_report"]
    assert "'tts_venv_imports'" in title and "'venv_recover_errors'" in title and "tts_worker_can_start" not in title


def test_every_step_of_the_update_is_inside_the_rescued_block() -> None:
    """Under ``any_errors_fatal`` one unrescued step stops the update of every host."""
    top = _task_file("packages_update.yml")

    assert len(top) == 1 and top[0]["block"] and top[0]["rescue"]


def test_an_interrupted_update_is_put_back_before_anything_else_touches_the_venv() -> None:
    update = _UPDATE.read_text(encoding="utf-8")
    main = [task["name"] for task in _task_file("main.yml")]
    recover = main.index("TTS Worker | Put back a venv an interrupted update left")

    assert update.index("tasks_from: recover") < update.index("tasks_from: code_only")
    assert recover < main.index("TTS Worker | Enforce venv target Python version (env-drift fix)")
    assert _task_file("main.yml")[recover]["tags"] == ["always"]
    assert _task_file("main.yml")[recover + 1]["ansible.builtin.assert"]["that"] == "venv_recover_error | length == 0"


def test_a_venv_that_was_not_put_back_is_neither_installed_into_nor_restarted() -> None:
    first = _task_file("recover.yml")
    asked = _task_file("can_start.yml")[2]["ansible.builtin.set_fact"]["tts_worker_can_start"]
    top = _task_file("packages_update.yml")[0]

    assert [task["tags"] for task in first] == [["always"]]
    assert "venv_unrecovered_paths" in asked and "_tts_start_import.rc" in asked
    assert "venv_unrecovered_paths" in top["vars"]["_tts_venv_blocked"]
    assert "not _tts_venv_blocked" in _update_task("TTS Worker | Update the venv")["when"]


def test_a_provision_with_a_working_venv_removes_the_update_copies() -> None:
    clear = next(
        t
        for t in _task_file("main.yml")
        if t["name"] == "TTS Worker | Clear the venv copies an interrupted update left"
    )

    assert clear["ansible.builtin.include_tasks"]["file"] == "../../_shared/tasks/venv_clear_copies.yml"
    assert clear["vars"]["venv_import_check"] == "{{ tts_worker_import_check }}"
    assert clear["vars"]["venv_path"] == "{{ tts_install_dir }}/venv"


def test_the_import_check_covers_what_the_worker_imports() -> None:
    worker = (_PACKAGES.parents[1] / "templates" / "tts-worker.py.j2").read_text(encoding="utf-8")
    defaults = yaml.safe_load((_PACKAGES.parents[1] / "defaults" / "main.yml").read_text(encoding="utf-8"))
    checked = defaults["tts_worker_import_check"]
    imported = set(re.findall(r"^(?:import|from) (\w+)", worker, re.MULTILINE))

    for module in imported - set(sys.stdlib_module_names) - {"tts_device"}:
        assert module in checked, module
    assert "multipart" in checked and "soundfile" in checked and "audioseal" in checked


@pytest.mark.parametrize("name", ["packages.yml", "watermark_packages.yml"])
def test_every_pip_run_is_bounded_on_the_node_and_uses_the_folder_beside_the_venv(name: str) -> None:
    """``timeout`` on the node, not ``async``: that needs rights on the node which nothing installs."""
    tasks = _all_tasks(_task_file(name))
    runs = [t for t in tasks if "'-m', 'pip', 'install'" in str(t.get("ansible.builtin.command", ""))]
    runs = [t for t in runs if "--dry-run" not in t["ansible.builtin.command"]["argv"]]

    assert runs and not [t for t in tasks if "async" in t or "ansible.builtin.pip" in t]
    for task in runs:
        argv = task["ansible.builtin.command"]["argv"]
        assert "'timeout', '-k', '30', " in argv and "tts_pip_" in argv, task["name"]
        # The recovery of an interrupted update waits for the folder this lock is on.
        locked = r"\{\{ \['flock', '-w', venv_lock_wait \| string, tts_install_dir,\s+'timeout'"
        assert re.match(locked, argv), task["name"]
        assert task["environment"]["TMPDIR"] == "{{ tts_pip_tmp_dir }}", task["name"]
        assert task["changed_when"] == f"'Successfully installed' in {task['register']}.stdout", task["name"]


@pytest.mark.parametrize(("cuda", "limit"), [(True, "1800"), (False, "600")])
def test_each_step_keeps_the_time_limit_it_had(cuda: bool, limit: str) -> None:
    argv = _argv("TTS Worker | Install torch from the index", _tts_torch_cuda=cuda)
    defaults = _defaults()

    assert argv[argv.index("timeout") + 3] == limit
    for name, seconds in (("torch_cuda_", 1800), ("", 600), ("watermark_", 900)):
        setting = f"AUTOBOT_TTS_PIP_{name.upper()}TIMEOUT"
        assert f"lookup('env', '{setting}') | default({seconds}, true)" in defaults[f"tts_pip_{name}timeout"]
    assert defaults["venv_lock_wait"] == 60
    watermark = _task_file("watermark_packages.yml")
    assert "tts_pip_watermark_timeout | string" in str(_all_tasks(watermark))


@pytest.mark.parametrize("name", ["packages.yml", "watermark_packages.yml"])
def test_the_temporary_folder_is_emptied_however_the_run_ends(name: str) -> None:
    tasks = _all_tasks(_task_file(name))
    after = [t for task in _task_file(name) for t in task.get("always", [])]
    removals = [t for t in tasks if t.get("ansible.builtin.file", {}).get("state") == "absent"]

    assert [t["ansible.builtin.include_tasks"]["file"] for t in after] == ["empty_pip_tmp.yml"]
    assert not removals  # removed only under the lock, by that file


def test_what_a_stopped_pip_left_is_emptied_before_the_packages_are_installed() -> None:
    tasks = _task_file("packages.yml")
    emptied = {"file": "empty_pip_tmp.yml", "apply": {"tags": ["tts", "packages", "deps"]}}
    before = tasks[: next(i for i, task in enumerate(tasks) if "always" in task)]

    assert emptied in [task.get("ansible.builtin.include_tasks") for task in before]


def test_a_check_run_does_not_become_the_service_account_to_empty_the_folder() -> None:
    (task,) = _task_file("empty_pip_tmp.yml")

    assert task["when"] == "not ansible_check_mode"  # the account may not exist on a first check run


def test_the_temporary_folder_is_emptied_only_while_no_pip_holds_the_lock(tmp_path: Path) -> None:
    (task,) = _task_file("empty_pip_tmp.yml")
    left = tmp_path / "pip-tmp" / "unpack" / "wheel"
    left.parent.mkdir(parents=True)
    left.write_text("in use", encoding="utf-8")
    facts = {"tts_install_dir": str(tmp_path), "tts_pip_tmp_dir": str(tmp_path / "pip-tmp")}
    env = jinja2.Environment(autoescape=True)
    argv = [env.from_string(part).render(**facts) for part in task["ansible.builtin.command"]["argv"]]
    other_run = os.open(tmp_path, os.O_RDONLY)
    try:
        fcntl.flock(other_run, fcntl.LOCK_EX)  # as its pip holds it
        subprocess.run(argv, check=True, timeout=30)  # nosec B603  # the role's own command, no shell
        assert left.exists()
    finally:
        os.close(other_run)

    subprocess.run(argv, check=True, timeout=30)  # nosec B603  # the role's own command, no shell

    assert (tmp_path / "pip-tmp").is_dir() and not list((tmp_path / "pip-tmp").iterdir())


def test_the_question_to_pip_holds_the_lock_and_has_a_time_limit() -> None:
    lists = {name: _defaults()[name] for name in ("tts_constrained_python_packages", "tts_speech_python_packages")}
    argv = _argv("TTS Worker | Ask whether anything else has to be installed", **lists, tts_watermark_enabled=False)

    assert argv[:8] == ["flock", "-w", "60", "/worker", "timeout", "-k", "30", "600"]
    assert "--dry-run" in argv


@pytest.mark.parametrize(
    "name", ["packages.yml", "torch_versions.yml", "packages_install.yml", "packages_update.yml", "empty_pip_tmp.yml"]
)
def test_every_package_task_follows_the_skip_dependencies_switch(name: str) -> None:
    """A selection that ran the choice of build without the card detection would pick the CPU build."""
    for task in _all_tasks(_task_file(name)):
        assert "deps" in task.get("tags", []) or task.get("tags") == ["always"], task["name"]


@pytest.mark.parametrize("prefix", ["TTS Worker | Install torch from the index", "TTS Worker | Replace a CUDA build"])
def test_a_changed_torch_restarts_the_worker(prefix: str) -> None:
    """A running service keeps the torch it loaded while its files change."""
    assert _task(prefix)["notify"] == "restart tts-worker"


def test_a_failed_install_keeps_a_torch_that_imports_and_only_that() -> None:
    block = _task("TTS Worker | Put the torch build for this node")
    keep = _task("TTS Worker | Keep the installed torch")

    assert _task("TTS Worker | Install torch from the index") in block["block"]
    assert keep in block["rescue"] and "import torch" in keep["ansible.builtin.command"]["argv"][-1]
    assert "failed_when" not in keep and "ignore_errors" not in keep  # no torch that imports: the run fails
    assert "_tts_torch_kept is not defined" in _task("TTS Worker | The installed torch build must match")["when"]


def test_pocket_tts_is_one_exact_version_stated_in_the_manifest() -> None:
    manifest = (repo_root() / "autobot-tts-worker" / "requirements.txt").read_text(encoding="utf-8")
    names = _defaults()["tts_speech_python_packages"]

    assert re.search(r"^pocket-tts==[0-9][0-9.]*$", manifest, re.MULTILINE)
    assert "{{ _tts_manifest_requirements['pocket-tts'] }}" in names
    assert not [name for name in names if name.startswith("pocket-tts")]
    assert "pocket-tts" in _task_file("manifest_requirements.yml")[0]["loop"]
