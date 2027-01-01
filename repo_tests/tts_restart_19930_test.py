# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19930: the update restarts the speech worker only after its venv was seen to import what the worker needs.

Run on the path where the dependency step is skipped (``--skip-tags deps``, ``--tags restart``): the check is all
that stands before the restart. The playbook's own ``when`` and the handler's are evaluated by ansible.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404  # runs ansible-playbook on this repository's task files
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend/ansible"
_ROLE = _ANSIBLE / "roles/tts-worker"
_PLAYBOOK = shutil.which("ansible-playbook")

pytestmark = pytest.mark.skipif(_PLAYBOOK is None, reason="ansible-playbook not installed")


def _restart_conditions() -> list[str]:
    """The ``when`` of the update's restart task, and the last condition of the role's restart handler."""
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    tasks = [task for play in plays for task in play.get("tasks") or []]
    restart = next(task for task in tasks if task.get("name") == "[PLAY 2] TTS | Restart service")
    handlers = yaml.safe_load((_ROLE / "handlers/main.yml").read_text(encoding="utf-8"))
    handler = next(h for h in handlers if h["name"] == "restart tts-worker")
    return [restart["when"], handler["when"][-1]]


def _restarts(tmp_path: Path, venv: str, check: bool = True) -> list[bool]:
    """Whether each of the two would restart, for a venv that imports, does not, is absent, or is a symlink."""
    install = tmp_path / "worker"
    install.mkdir()
    if venv != "absent":
        real = tmp_path / "elsewhere" if venv == "symlinked-broken" else install / "venv"
        (real / "bin").mkdir(parents=True)
        (real / "bin/python").write_text(f"#!/bin/sh\nexit {0 if venv == 'imports' else 1}\n", encoding="utf-8")
        (real / "bin/python").chmod(0o755)
        if venv == "symlinked-broken":
            (install / "venv").symlink_to(real)
    tasks: list[dict] = [{"ansible.builtin.include_tasks": str(_ROLE / "tasks/can_start.yml")}] if check else []
    for index, condition in enumerate(_restart_conditions()):
        tasks.append({"ansible.builtin.debug": {"msg": f"RESTART{{{{ '-{index}' }}}}"}, "when": condition})
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "npu", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    inventory = tmp_path / "inventory"
    inventory.write_text("[npu]\nlocalhost ansible_connection=local\n", encoding="utf-8")
    facts = {
        "tts_install_dir": str(install),
        "tts_user": "nobody",
        "tts_worker_import_check": "import pocket_tts",
        "ansible_become": False,
        "tts_worker_installed": True,
    }
    args = [_PLAYBOOK, "-i", str(inventory), str(play), "-e", json.dumps(facts)]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603
    assert done.returncode == 0, done.stdout[-1500:]
    return [f"RESTART-{index}" in done.stdout for index in (0, 1)]


@pytest.mark.parametrize(
    ("venv", "restarts"),
    [("imports", True), ("does-not-import", False), ("symlinked-broken", False), ("absent", False)],
)
def test_only_a_venv_seen_to_import_is_restarted_onto(tmp_path: Path, venv: str, restarts: bool) -> None:
    assert _restarts(tmp_path, venv) == [restarts, restarts]


def test_a_role_run_asks_whether_the_worker_can_start_under_any_tag_choice() -> None:
    """`--skip-tags deploy` leaves code_only.yml out, and the handler restarts only on an answer."""
    tasks = yaml.safe_load((_ROLE / "tasks/main.yml").read_text(encoding="utf-8"))
    names = [t["name"] for t in tasks]
    asked = names.index("TTS Worker | See that the worker can start, whatever this run's tags")
    step = tasks[asked]
    packages = names.index("TTS Worker | Install the Python packages")

    assert step["ansible.builtin.include_tasks"]["file"] == "can_start.yml"
    assert step["tags"] == ["always"] and step["ansible.builtin.include_tasks"]["apply"]["tags"] == ["always"]
    assert "when" not in step and asked > packages


def test_a_venv_nobody_asked_is_not_restarted_onto(tmp_path: Path) -> None:
    """An undefined answer is not a yes."""
    assert _restarts(tmp_path, "imports", check=False) == [False, False]


def test_the_check_runs_whatever_the_update_is_told_to_run() -> None:
    text = (_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8")
    plays = yaml.safe_load(text)
    tasks = [task for play in plays for task in play.get("tasks") or []]
    names = [task.get("name") for task in tasks]
    check = names.index("[PLAY 2] TTS | See that the worker can start before any restart (#19930)")

    assert tasks[check]["tags"] == ["always"] and tasks[check]["ansible.builtin.include_role"]["apply"]["tags"] == [
        "always"
    ]
    packages = names.index("[PLAY 2] TTS | Bring the speech packages to what a new install has (#19930)")
    assert packages < check < names.index("[PLAY 2] TTS | Restart service")


@pytest.mark.parametrize(
    ("setting", "forced"), [("auto", "false"), (True, "false"), (False, "true"), ("false", "true")]
)
def test_a_node_said_to_have_no_card_keeps_speech_off_it(tmp_path: Path, setting: object, forced: str) -> None:
    line = next(
        line
        for line in (_ROLE / "templates/tts-worker.env.j2").read_text(encoding="utf-8").splitlines()
        if line.startswith("TTS_FORCE_CPU=")
    )
    play = tmp_path / "play.yml"
    task = {"ansible.builtin.debug": {"msg": line}}
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": [task]}]), encoding="utf-8")
    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(play), "-e", json.dumps({"tts_has_gpu": setting})]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert f"TTS_FORCE_CPU={forced}" in done.stdout, done.stdout[-1500:]


@pytest.mark.parametrize(
    "flags",
    [[], ["--skip-tags", "deps"], ["--tags", "deps"], ["--skip-tags", "restart"]],
    ids=["full", "no-deps", "deps-only", "no-restart-task"],
)
def test_an_update_that_changed_a_worker_file_restarts_it_once(tmp_path: Path, flags: list[str]) -> None:
    """The play's restart task and the role's handler, each with its own condition and the run's tags."""
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    play = next(
        p for p in plays if any(t.get("name") == "[PLAY 2] TTS | Restart service" for t in p.get("tasks") or [])
    )
    restart = next(t for t in play["tasks"] if t.get("name") == "[PLAY 2] TTS | Restart service")
    handlers = yaml.safe_load((_ROLE / "handlers/main.yml").read_text(encoding="utf-8"))
    handler = next(h for h in handlers if h["name"] == "restart tts-worker")
    changed = [  # a worker file (code_only.yml), and a package (packages.yml): each notifies under its own tag
        {"ansible.builtin.debug": {"msg": tag}, "changed_when": True, "notify": "restart tts-worker", "tags": [tag]}
        for tag in ("deploy", "deps")
    ]
    explicit = {
        "ansible.builtin.debug": {"msg": "RESTART{{ '-task' }}"},
        "when": restart["when"],
        "tags": restart["tags"],
    }
    stub = {
        "hosts": "npu",
        "gather_facts": False,
        "vars": {"tts_update_restarts": play["vars"]["tts_update_restarts"]},
        "tasks": [*changed, explicit],
        "handlers": [
            {
                "name": handler["name"],
                "ansible.builtin.debug": {"msg": "RESTART{{ '-handler' }}"},
                "when": handler["when"],
            }
        ],
    }
    (tmp_path / "play.yml").write_text(yaml.safe_dump([stub]), encoding="utf-8")
    (tmp_path / "inventory").write_text("[npu]\nlocalhost ansible_connection=local\n", encoding="utf-8")
    facts = json.dumps({"tts_worker_can_start": True, "tts_worker_installed": True})
    args = [_PLAYBOOK, "-i", str(tmp_path / "inventory"), str(tmp_path / "play.yml"), "-e", facts, *flags]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert done.returncode == 0, done.stdout[-1500:]
    assert done.stdout.count("RESTART-task") + done.stdout.count("RESTART-handler") == 1, done.stdout[-1500:]


@pytest.mark.parametrize(
    ("body", "readable", "applied"),
    [("exit 0", True, True), ("exit 1", True, False), ("exit 0", False, False)],
    ids=["imports", "does-not-import", "address-unreadable"],
)
def test_applying_a_secret_restarts_also_on_an_unchanged_file_and_succeeds_only_then(
    tmp_path: Path, body: str, readable: bool, applied: bool
) -> None:
    """The caller reports success as applied. The file here already holds the value: an earlier apply wrote it."""
    play = yaml.safe_load((_ANSIBLE / "apply-secrets.yml").read_text(encoding="utf-8"))[0]
    by_name = {t["name"]: t for t in play["tasks"]}
    asked = by_name["Apply Secrets | See that the worker can start before any restart"]
    failing = by_name["Apply Secrets | Fail where the worker was not restarted"]
    handler = play["handlers"][0]
    names = list(by_name)
    assert names.index(asked["name"]) < names.index("Apply Secrets | Render TTS worker .env (hf_token)")
    (tmp_path / "venv/bin").mkdir(parents=True)
    (tmp_path / "venv/bin/python").write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    (tmp_path / "venv/bin/python").chmod(0o755)
    render = by_name["Apply Secrets | Render TTS worker .env (hf_token)"]
    (tmp_path / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    written = {
        "ansible.builtin.copy": {"content": "TOKEN=x\n", "dest": str(tmp_path / ".env")},
        **{key: render[key] for key in ("when", "changed_when", "notify") if key in render},
    }
    stub = {
        "hosts": "npu",
        "gather_facts": False,
        "tasks": [{"ansible.builtin.include_tasks": str(_ANSIBLE / asked["ansible.builtin.include_tasks"]["file"])}],
        "handlers": [
            {
                "name": handler["name"],
                "ansible.builtin.debug": {"msg": "RESTART{{ '-handler' }}"},
                "when": handler["when"],
            }
        ],
    }
    stub["tasks"] += [written, failing]
    (tmp_path / "play.yml").write_text(yaml.safe_dump([stub]), encoding="utf-8")
    (tmp_path / "inventory").write_text("[npu]\nlocalhost ansible_connection=local\n", encoding="utf-8")
    facts = {
        "tts_install_dir": str(tmp_path),
        "tts_user": "nobody",
        "tts_worker_import_check": "import pocket_tts",
        "ansible_become": False,
        "redis_address_readable": readable,
    }
    args = [_PLAYBOOK, "-i", str(tmp_path / "inventory"), str(tmp_path / "play.yml"), "-e", json.dumps(facts)]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert (done.returncode == 0) is applied, done.stdout[-1500:]
    assert ("RESTART-handler" in done.stdout) is applied
    assert ("The secret is not in use" in done.stdout) is not applied


_SPEECH_STEPS = {
    "[PLAY 2] TTS | Put back a venv an interrupted update left (#19930)": "here",
    "[PLAY 2] TTS | Refresh deployed TTS worker service files (#12886)": "installed",
    "[PLAY 2] TTS | Bring the speech packages to what a new install has (#19930)": "here",
    "[PLAY 2] TTS | See that the worker can start before any restart (#19930)": "here",
    "[PLAY 2] TTS | Restart service": "installed",
    "[PLAY 2] Verify | TTS worker carries the streaming route (#12886, #12959)": "installed",
    "[PLAY 2] Verify | Fail if the TTS worker was not refreshed (#12886, #12959)": "installed",
}


def _speech_report() -> dict:
    """The update's report of what it did to the packages, without its tags."""
    tasks = yaml.safe_load((_ROLE / "tasks/packages_update.yml").read_text(encoding="utf-8"))
    pending = list(tasks)
    while pending:
        task = pending.pop()
        if task["name"] == "TTS Worker | Report what the update did to the speech packages":
            return {"ansible.builtin.set_fact": task["ansible.builtin.set_fact"]}
        pending += task.get("block", []) + task.get("rescue", [])
    raise AssertionError("no report task in packages_update.yml")


@pytest.mark.parametrize(
    ("group", "roles", "deployed", "here", "installed"),
    [
        ("ai_stack", ["tts-worker"], True, True, True),  # the speech worker alone, in no npu group
        ("npu", ["npu-worker"], True, True, True),  # served before this, with no tts-worker token
        ("ai_stack", ["tts-worker"], False, True, False),  # assigned, not installed: told so, nothing restarted
        ("npu", ["npu-worker"], False, False, False),
        ("ai_stack", ["ai-stack"], False, False, False),
    ],
    ids=["speech-only", "npu-with-worker", "assigned-not-installed", "npu-without", "neither"],
)
def test_the_speech_steps_follow_the_worker_not_a_group(
    tmp_path: Path, group: str, roles: list[str], deployed: bool, here: bool, installed: bool
) -> None:
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    play = next(
        p for p in plays if any(t.get("name") == "[PLAY 2] TTS | Restart service" for t in p.get("tasks") or [])
    )
    by_name = {t.get("name"): t for t in play["tasks"]}
    group_vars = yaml.safe_load((_ANSIBLE / "inventory/group_vars/all.yml").read_text(encoding="utf-8"))
    find = {k: v for k, v in by_name["[PLAY 2] TTS | Find a deployed speech worker (#19930)"].items() if k != "become"}
    if deployed:
        (tmp_path / "autobot-tts-worker").mkdir()
        (tmp_path / "autobot-tts-worker/tts-worker.py").write_text("", encoding="utf-8")
    facts_of_a_good_run = {
        "tts_worker_can_start": True,
        "tts_stream_route": {"rc": 0, "stdout": "1"},
        "venv_install_error": "",
        "venv_imports": True,
        "_tts_torch_before": {"stdout": ""},
        "_tts_torch_build_after": {"stdout": ""},
    }
    report = [
        {**_speech_report(), "when": "tts_worker_here | bool"},
        {"ansible.builtin.debug": {"var": "tts_packages_report"}, "when": "tts_worker_here | bool"},
    ]
    asked = [
        {"ansible.builtin.debug": {"msg": f"STEP{{{{ '-{index}' }}}}"}, "when": by_name[name]["when"]}
        for index, name in enumerate(_SPEECH_STEPS)
    ]
    stub = {
        "hosts": group,
        "gather_facts": False,
        "vars": {
            **{key: play["vars"][key] for key in ("tts_worker_installed", "tts_worker_here")},
            "role_tts_worker_active": group_vars["role_tts_worker_active"],
        },
        "tasks": [find, *asked, *report],
    }
    (tmp_path / "play.yml").write_text(yaml.safe_dump([stub]), encoding="utf-8")
    (tmp_path / "inventory").write_text(f"[{group}]\nlocalhost ansible_connection=local\n", encoding="utf-8")
    facts = {"autobot": {"base_dir": str(tmp_path)}, "node_roles": roles, **facts_of_a_good_run}
    args = [_PLAYBOOK, "-i", str(tmp_path / "inventory"), str(tmp_path / "play.yml"), "-e", json.dumps(facts)]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert done.returncode == 0, done.stdout[-1500:]
    ran = [f"STEP-{index}" in done.stdout for index in range(len(_SPEECH_STEPS))]
    assert ran == [here if needs == "here" else installed for needs in _SPEECH_STEPS.values()]
    assert ("no worker deployed, not restarted" in done.stdout) is (here and not installed)


@pytest.mark.parametrize(
    ("worker", "deployed", "passes"),
    [
        ('@app.post("/tts/synthesize/stream")', True, True),
        ('@app.post("/tts/synthesize")', True, False),  # grep -c counts 0 and exits 1
        (None, True, False),  # found earlier in the run, unreadable now: grep exits 2
        (None, False, True),  # no worker on this node: not asked
    ],
    ids=["refreshed", "not-refreshed", "file-missing", "no-worker"],
)
def test_the_update_fails_on_a_worker_that_was_not_refreshed(
    tmp_path: Path, worker: str | None, deployed: bool, passes: bool
) -> None:
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    by_name = {t.get("name"): t for play in plays for t in play.get("tasks") or []}
    names = (
        "[PLAY 2] Verify | TTS worker carries the streaming route (#12886, #12959)",
        "[PLAY 2] Verify | Fail if the TTS worker was not refreshed (#12886, #12959)",
    )
    tasks = [{key: value for key, value in by_name[name].items() if key != "become"} for name in names]
    if worker is not None:
        (tmp_path / "tts-worker.py").write_text(worker + "\n", encoding="utf-8")
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]), encoding="utf-8")
    facts = json.dumps(
        {"autobot": {"base_dir": str(tmp_path)}, "tts_install_dir": str(tmp_path), "tts_worker_installed": deployed}
    )
    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(play), "-e", facts]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False)  # nosec B603

    assert (done.returncode == 0) is passes, done.stdout[-1500:]


@pytest.mark.parametrize(
    ("value", "passes"),
    [(None, True), ("45", True), ("10m", False), ("0", False), ("-5", False), ("1.5", False)],
    ids=["unset", "seconds", "with-unit", "zero", "negative", "fraction"],
)
@pytest.mark.parametrize("limit", ["upgrade_", "torch_cuda_", "", "watermark_"])
def test_a_pip_limit_that_is_not_a_positive_whole_number_stops_the_run(
    tmp_path: Path, limit: str, value: str | None, passes: bool
) -> None:
    defaults = yaml.safe_load((_ROLE / "defaults/main.yml").read_text(encoding="utf-8"))
    limits = {name: text for name, text in defaults.items() if name.startswith("tts_pip_") and "timeout" in name}
    play = tmp_path / "play.yml"
    task = {"ansible.builtin.include_tasks": str(_ROLE / "tasks/pip_limits.yml")}
    stub = {"hosts": "localhost", "gather_facts": False, "vars": limits, "tasks": [task]}
    play.write_text(yaml.safe_dump([stub]), encoding="utf-8")
    env = {key: text for key, text in os.environ.items() if not key.startswith("AUTOBOT_TTS_PIP_")}
    if value is not None:
        env[f"AUTOBOT_TTS_PIP_{limit.upper()}TIMEOUT"] = value
    args = [_PLAYBOOK, "-i", "localhost,", "-c", "local", str(play)]
    # Fixed argv, no shell: this repository's own task files in a temporary folder.
    done = subprocess.run(  # nosec B603
        args, capture_output=True, text=True, timeout=120, cwd=tmp_path, check=False, env=env
    )

    assert (done.returncode == 0) is passes, done.stdout[-1500:]


@pytest.mark.parametrize(
    ("name", "first_pip_step"),
    [
        ("main.yml", "TTS Worker | Upgrade pip in venv"),
        ("packages.yml", "TTS Worker | Empty pip's temporary folder"),
        ("watermark_packages.yml", "TTS Worker | Read the watermark package requirements (#23316)"),
    ],
)
def test_the_pip_limits_are_checked_before_the_pip_steps(name: str, first_pip_step: str) -> None:
    tasks = yaml.safe_load((_ROLE / "tasks" / name).read_text(encoding="utf-8"))
    names = [task["name"] for task in tasks]
    asked = names.index("TTS Worker | Check the pip time limits (#19930)")

    assert tasks[asked]["ansible.builtin.include_tasks"]["file"] == "pip_limits.yml"
    assert asked < names.index(first_pip_step)
