# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24030: every render of a Redis address asks for the one in use first, from the file the service loads.

What ``_shared/tasks/keep_redis_address.yml`` then does is tested with real ansible in
``repo_tests/ansible_keeps_redis_address_in_use_24030_test.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_KEEP = _ANSIBLE / "_shared" / "tasks" / "keep_redis_address.yml"

#: template -> the role variable it reads the address from
_TEMPLATES = {
    "autobot-slm-backend.service.j2": "slm_manager_redis_host",
    "slm-agent.service.j2": "slm_agent_redis_host",
    "backend.env.j2": "backend_redis_host",
    "npu-worker.env.j2": "npu_redis_host",
    "tts-worker.env.j2": "tts_redis_host",
    "ai-stack.env.j2": "ai_redis_host",
    "autobot-browser-worker.env.j2": "browser_redis_host",
}
#: Used only by site.yml, deploy-full.yml and deploy-native-services.yml, which need an inventory with `redis_host`.
_STATIC_ONLY = {"roles/backend_services/tasks/main.yml"}


def _flat(tasks) -> list[dict]:
    found: list[dict] = []
    for task in tasks or []:
        children = [
            task[key] for key in ("block", "rescue", "always", "pre_tasks", "tasks", "post_tasks") if key in task
        ]
        found += [inner for child in children for inner in _flat(child)] if children else [task]
    return found


def _conditions(task: dict) -> set[str]:
    when = task.get("when") or []
    return {str(condition) for condition in (when if isinstance(when, list) else [when])}


def _renders() -> list[tuple[str, str, dict, dict | None]]:
    """(file, template, render task, the last include of the shared task before it) in the whole tree."""
    found = []
    for path in [*_ANSIBLE.glob("*.yml"), *_ANSIBLE.glob("playbooks/*.yml"), *_ANSIBLE.glob("roles/*/tasks/*.yml")]:
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in _TEMPLATES):
            continue
        kept = None
        for task in _flat(yaml.safe_load(text)):
            include = task.get("ansible.builtin.include_tasks")
            if isinstance(include, dict) and str(include.get("file", "")).endswith(_KEEP.name):
                kept = task
            source = (task.get("ansible.builtin.template") or task.get("template") or {}).get("src", "")
            if Path(str(source)).name in _TEMPLATES:
                found.append((path.relative_to(_ANSIBLE).as_posix(), Path(source).name, task, kept))
    return found


def test_every_render_of_a_redis_address_asks_for_the_one_in_use_first() -> None:
    renders = [render for render in _renders() if render[0] not in _STATIC_ONLY]
    assert {template for _file_name, template, _task, _kept in renders} == set(_TEMPLATES)
    for where, template, task, kept in renders:
        assert kept is not None, f"{where} renders {template} without {_KEEP.name} before it"
        assert _conditions(kept) <= _conditions(task), f"{where}: the render runs where the check does not"
        assert kept["vars"]["redis_address_var"] == _TEMPLATES[template], where
        assert "redis_address_readable" in str(task.get("when")), f"{where} would overwrite an unreadable file"
        assert set(task.get("tags", [])) <= set(kept.get("tags", task.get("tags", []))), f"{where}: tags differ"


@pytest.mark.parametrize(
    "role, unit",
    [
        ("ai-stack", "autobot-ai-stack.service.j2"),
        ("npu-worker", "autobot-npu-worker.service.j2"),
        ("tts-worker", "autobot-tts-worker.service.j2"),
    ],
)
def test_the_file_the_service_loads_is_read_first(role: str, unit: str) -> None:
    """Two files hold the address. Reading the other one first would replace the address really in use."""
    text = (_ANSIBLE / "roles" / role / "templates" / unit).read_text(encoding="utf-8")
    loaded = [line.split("=", 1)[1].lstrip("-") for line in text.splitlines() if line.startswith("EnvironmentFile=")]
    kept = [found[3] for found in _renders() if found[0].startswith(f"roles/{role}/")]
    assert loaded and kept
    for include in kept:
        assert include is not None and include["vars"]["redis_address_files"][0] in loaded, (role, loaded)


def test_the_update_summary_shows_the_findings() -> None:
    text = (_ANSIBLE / "playbooks" / "update-all-nodes.yml").read_text(encoding="utf-8")
    assert "Redis address: {{ redis_address_lines" in text
    assert "'fleet_redis_problem'" in text and "'redis_address_findings'" in text


def test_a_run_limited_with_tags_shows_the_findings_too() -> None:
    plays = yaml.safe_load((_ANSIBLE / "playbooks" / "update-all-nodes.yml").read_text(encoding="utf-8"))
    tasks = [task for play in plays for task in _flat([play])]
    shown = [task for task in tasks if "redis_address_lines" in str(task)]
    assert len(shown) == 2, "one task collects the findings, one shows them"
    assert all("always" in task.get("tags", []) for task in shown)
