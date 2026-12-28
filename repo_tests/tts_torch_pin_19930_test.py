# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19930, #13766: the TTS role installs the pinned torch, built for the node, and refuses a bare one."""

from __future__ import annotations

import re
from pathlib import Path

import jinja2
import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests.gpu_torch_replaces_cpu_build_19805_test import _installed_after

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_MAIN = _ANSIBLE / "roles" / "tts-worker" / "tasks" / "main.yml"
_UPDATE = _ANSIBLE / "playbooks" / "update-all-nodes.yml"


def _task_file(name: str) -> list[dict]:
    return yaml.safe_load((_MAIN.parent / name).read_text(encoding="utf-8"))


def _all_tasks(tasks: list[dict]) -> list[dict]:
    """*tasks*, and the tasks inside their ``block`` and ``rescue``."""
    inner = [t for task in tasks for key in ("block", "rescue") for t in task.get(key, [])]
    return tasks + (_all_tasks(inner) if inner else [])


def _task(prefix: str) -> dict:
    tasks = _all_tasks(_task_file(_MAIN.name))
    found = [t for t in tasks if str(t.get("name", "")).startswith(prefix)]
    assert len(found) == 1, f"expected one task starting {prefix!r}, found {len(found)}"
    return found[0]


def _pin_read_from(constraints: str) -> str:
    """What the role's own pattern takes from *constraints*; empty when it takes nothing."""
    expression = _task("TTS Worker | Read the pinned torch")["ansible.builtin.set_fact"]["_tts_torch_pin"]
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
    pip = _task("TTS Worker | Install torch from the index")["ansible.builtin.pip"]
    flags = jinja2.Environment(autoescape=True, undefined=jinja2.StrictUndefined)
    flags.filters["bool"] = _bool
    rendered = flags.from_string(pip["extra_args"]).render(
        _tts_torch_cuda=cuda, backend_torch_cuda_index_url="CUDA", tts_torch_cpu_index_url="CPU"
    )

    assert pip["name"] == ["{{ _tts_torch_pin }}"]
    assert rendered.split()[:3] == ["--upgrade", "--index-url", index]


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
    pip = _task(prefix)["ansible.builtin.pip"]
    forced = ["--force-reinstall"] if pip["state"] == "forcereinstall" else []
    words = pip["extra_args"].split()
    return forced + words[: words.index("--index-url")]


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


def test_the_update_says_that_it_does_not_change_packages() -> None:
    text = _UPDATE.read_text(encoding="utf-8")

    assert "[PLAY 2] TTS | This update leaves the worker's packages as they are" in text


@pytest.mark.parametrize("prefix", ["TTS Worker | Install torch from the index", "TTS Worker | Replace a CUDA build"])
def test_a_changed_torch_restarts_the_worker(prefix: str) -> None:
    """A running service keeps the torch it loaded while its files change."""
    assert _task(prefix)["notify"] == "restart tts-worker"


def test_a_failed_install_keeps_a_torch_that_imports_and_only_that() -> None:
    block = _task("TTS Worker | Put the torch build for this node")
    keep = _task("TTS Worker | Keep the installed torch")

    assert block["block"][0]["name"].startswith("TTS Worker | Install torch from the index")
    assert keep in block["rescue"] and "import torch" in keep["ansible.builtin.command"]["argv"][-1]
    assert "failed_when" not in keep and "ignore_errors" not in keep  # no torch that imports: the run fails
    assert "_tts_torch_kept is not defined" in _task("TTS Worker | The installed torch build must match")["when"]


def test_pocket_tts_is_one_exact_version_stated_in_the_manifest() -> None:
    manifest = (repo_root() / "autobot-tts-worker" / "requirements.txt").read_text(encoding="utf-8")
    names = _task("TTS Worker | Install pocket-tts")["ansible.builtin.pip"]["name"]

    assert re.search(r"^pocket-tts==[0-9][0-9.]*$", manifest, re.MULTILINE)
    assert "{{ _tts_manifest_requirements['pocket-tts'] }}" in names
    assert not [name for name in names if name.startswith("pocket-tts")]
    assert "pocket-tts" in _task_file("manifest_requirements.yml")[0]["loop"]
