# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#20082: a failed model or GPU download retries, and its failure says what failed and how much room was left."""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_ROLE = _ANSIBLE / "roles" / "llm"
_BACKEND = _ANSIBLE / "roles" / "backend"
#: Every playbook that runs the whole backend role, and with it the GPU install. The builtin updater
#: (``update-all-nodes.yml``) runs only single task files of the role, so an update downloads no GPU packages.
_GPU_INSTALL_PLAYBOOKS = {
    "deploy.yml",
    "playbooks/deploy-backend-local.yml",
    "playbooks/deploy-backend-remote.yml",
    "playbooks/deploy_role.yml",
    "playbooks/provision-fleet-roles.yml",
    "setup-user-backend.yml",
    "site.yml",
}


def _pull_block() -> dict:
    tasks = yaml.safe_load((_ROLE / "tasks" / "main.yml").read_text(encoding="utf-8"))
    return next(t for t in tasks if any("ollama pull" in str(step) for step in t.get("block") or []))


def _retries(task: dict) -> bool:
    return bool(task.get("until") and task.get("retries"))


def test_the_pull_retries_with_values_the_role_defines() -> None:
    pull = next(step for step in _pull_block()["block"] if "ollama pull" in str(step))
    assert _retries(pull) and pull["failed_when"] == "_model_pull.rc != 0"
    defaults = yaml.safe_load((_ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["llm_pull_retries"] > 0 and defaults["llm_pull_retry_delay"] > 0


def test_the_failure_names_the_model_and_the_free_space_and_still_fails() -> None:
    rescue = _pull_block()["rescue"]
    assert "df -h" in str(rescue[0]) and rescue[0]["failed_when"] is False
    message = rescue[-1]["ansible.builtin.fail"]["msg"]
    assert "attribute='item'" in message and "_llm_models_disk" in message


def test_contrast_a_pull_without_retries_is_seen() -> None:
    assert not _retries({"ansible.builtin.command": {"cmd": "ollama pull x"}})


def _backend_tasks() -> list[dict]:
    return list(_walk(yaml.safe_load((_BACKEND / "tasks" / "main.yml").read_text(encoding="utf-8"))))


def _walk(tasks: list | None):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key))


def test_the_gpu_torch_install_retries_then_stops_its_host_with_the_reason() -> None:
    tasks = _backend_tasks()
    install = next(t for t in tasks if t.get("register") == "_gpu_torch_install")
    assert _retries(install) and install["ignore_errors"] is True, "the reason is given by the task that stops the host"
    defaults = yaml.safe_load((_BACKEND / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["backend_torch_install_retries"] > 0 and defaults["backend_torch_install_retry_delay"] > 0
    disk, stop = tasks[tasks.index(install) + 1 : tasks.index(install) + 3]
    assert "df -h" in str(disk) and disk["failed_when"] is False
    message = stop["ansible.builtin.fail"]["msg"]
    assert "CUDA torch" in message and "_gpu_torch_disk" in message
    assert disk["when"] == stop["when"] == "_gpu_torch_install is failed"


def _runs_whole_backend_role(play: dict) -> bool:
    roles = [r if isinstance(r, str) else r.get("role") or r.get("name") for r in play.get("roles") or []]
    tasks = [t for section in ("pre_tasks", "tasks", "post_tasks") for t in _walk(play.get(section))]
    calls = [
        t.get(f"{ns}{verb}_role") for t in tasks for ns in ("ansible.builtin.", "") for verb in ("include", "import")
    ]
    whole = [c for c in calls if isinstance(c, dict) and c.get("tasks_from", "main") in ("main", "main.yml")]
    return "backend" in roles or any(c.get("name") == "backend" for c in whole)


def _backend_plays() -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for path in [*sorted(_ANSIBLE.glob("*.yml")), *sorted((_ANSIBLE / "playbooks").glob("*.yml"))]:
        plays = yaml.safe_load(path.read_text(encoding="utf-8"))
        hits = [p for p in plays or [] if isinstance(p, dict) and _runs_whole_backend_role(p)]
        if hits:
            found[path.relative_to(_ANSIBLE).as_posix()] = hits
    return found


def test_a_failed_download_stops_one_host_and_the_paths_that_download_are_known() -> None:
    """The updater's play stops the fleet on any error; the plays that run the GPU install must not."""
    found = _backend_plays()
    assert set(found) == _GPU_INSTALL_PLAYBOOKS
    strict = [n for n, plays in found.items() for p in plays if p.get("any_errors_fatal") or "max_fail_percentage" in p]
    assert not strict, f"one failed download would stop every node in {strict}"


def test_contrast_a_partial_run_of_the_role_is_not_a_gpu_install() -> None:
    unit = {"tasks": [{"block": [{"ansible.builtin.include_role": {"name": "backend", "tasks_from": "unit_only"}}]}]}
    whole = {"tasks": [{"block": [{"ansible.builtin.include_role": {"name": "backend"}}]}]}
    assert not _runs_whole_backend_role(unit) and _runs_whole_backend_role(whole)
