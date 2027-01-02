# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A service we write starts a Python module or a script that is in the repository (#24343).

``deploy-native-services.yml`` wrote three units whose ``python -m`` modules never existed. With
``Restart=always`` such a unit ends at its start and is started again and again.

Read: every ``ExecStart*=`` line in the playbooks, roles and templates under ``autobot-slm-backend/ansible``
and in every tracked ``*.service`` / ``*.service.j2`` file. A ``-m a.b`` target needs a tracked
``a/b.py`` or ``a/b/__main__.py`` under any directory; a ``.py`` / ``.js`` target needs a tracked file of
that name, or its ``.j2`` template. Folders are not compared: units name deployed paths, mostly through
variables, so a file of the same name anywhere in the repository satisfies a script target. It does not
read which ``PYTHONPATH`` or folder the unit runs with.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import tracked_paths, tracked_paths_if_any

_ROOT = repo_root()
_ANSIBLE = "autobot-slm-backend/ansible/"
_UNIT_SUFFIXES = (".service", ".service.j2")
_EXEC = re.compile(r"^\s*ExecStart(?:Pre|Post)?=(.*)$", re.MULTILINE)
_MODULE = re.compile(r"\s-m\s+([^\s\"']+)")
_SCRIPT = re.compile(r"[^\s\"'=]+\.(?:py|js)(?=[\s\"']|$)")
#: ``-m`` targets that come from an installed package, not from this repository.
_INSTALLED_MODULES = frozenset({"uvicorn", "celery"})

#: Fewer ``ExecStart`` targets than this means the line patterns stopped matching.
_MIN_TARGETS = 8

#: (file, target) -> why it may name something the repository lacks. An entry that no longer matches fails.
_KNOWN_MISSING: dict[tuple[str, str], str] = {
    (f"{_ANSIBLE}roles/agent_config/templates/autobot-agent.service.j2", "autobot_agent.main"): (
        "#24343: deploy-agent-config.yml writes this unit; what it should start is not decided"
    ),
    (f"{_ANSIBLE}roles/distributed_setup/templates/autobot-coordinator.service.j2", "autobot_user_backend.main"): (
        "#24343: deploy-distributed-setup.yml writes this unit; what it should start is not decided"
    ),
}


def _unit_sources(paths: list[str]) -> list[str]:
    return [
        p
        for p in paths
        if p.endswith(_UNIT_SUFFIXES) or (p.startswith(_ANSIBLE) and p.endswith((".yml", ".yaml", ".j2")))
    ]


REACH = declare(
    "service-start-targets-24343",
    discover=lambda root: _unit_sources(tracked_paths_if_any(Path(root))),
    roots=("autobot-infrastructure", "autobot-slm-backend/ansible", "scripts"),
    what="unit files and Ansible files that may start a service",
    # 554 when declared; pinned because the base has no such declaration to measure yet
    floor=530,
    growth=50,
)


def _targets(text: str) -> list[str]:
    """The modules and scripts the ``ExecStart*=`` lines of ``text`` name, continuation lines joined."""
    found = []
    for command in _EXEC.findall(re.sub(r"\\\n\s*", " ", text)):
        found += _MODULE.findall(command)
        found += _SCRIPT.findall(command)
    return found


def _exists(target: str, paths: list[str]) -> bool:
    if target.endswith((".py", ".js")):
        name = target.rsplit("/", 1)[-1]
        wanted = (name, f"{name}.j2")
    else:
        parts = target.split(".")
        if target in _INSTALLED_MODULES:
            return True
        if not all(part.isidentifier() for part in parts):
            return False
        wanted = ("/".join(parts) + ".py", "/".join(parts) + "/__main__.py")
    return any(p == w or p.endswith(f"/{w}") for p in paths for w in wanted)


def _missing(sources: dict[str, str], paths: list[str]) -> set[tuple[str, str]]:
    return {(rel, t) for rel, text in sources.items() for t in _targets(text) if not _exists(t, paths)}


def _live() -> tuple[dict[str, str], list[str]]:
    sources = {rel: (_ROOT / rel).read_text(encoding="utf-8") for rel in REACH.examined(_ROOT)}
    return sources, list(tracked_paths(_ROOT))


def test_every_service_starts_something_the_repository_has() -> None:
    sources, paths = _live()
    started = sum(len(_targets(text)) for text in sources.values())
    assert started >= _MIN_TARGETS, f"the sweep read only {started} targets; fix the sweep"
    new = sorted(_missing(sources, paths) - _KNOWN_MISSING.keys())
    assert new == [], f"a service starts a module or script that is not in the repository: {new}"


def test_the_known_missing_list_only_shrinks() -> None:
    sources, paths = _live()
    stale = sorted(_KNOWN_MISSING.keys() - _missing(sources, paths))
    assert stale == [], f"no longer missing -- delete the entry: {stale}"


def test_the_units_the_native_playbook_wrote_are_caught() -> None:
    """Contrast: the three lines #24343 removed, beside forms that are fine."""
    unit = (
        "ExecStart={{ venv }}/bin/python -m src.npu_worker.main\n"
        "ExecStart={{ base }}/venv/bin/python -m docker.ai-stack.ai_server\n"
        "ExecStart={{ base }}/venv/bin/python -m docker.npu-worker.npu_worker\n"
        "ExecStart={{ venv }}/bin/python -m slm.agent.agent \\\n    --config x\n"
        "ExecStart={{ dir }}/venv/bin/python {{ dir }}/npu-worker.py\n"
        "ExecStart={{ dir }}/venv/bin/python {{ dir }}/gone.py\n"
    )
    paths = ["pkg/slm/agent/agent.py", "roles/npu-worker/templates/npu-worker.py.j2"]
    assert {target for _, target in _missing({"x.service": unit}, paths)} == {
        "src.npu_worker.main",
        "docker.ai-stack.ai_server",
        "docker.npu-worker.npu_worker",
        "}}/gone.py",
    }


def test_the_native_playbook_takes_the_npu_worker_from_its_role() -> None:
    text = (_ROOT / _ANSIBLE / "playbooks" / "deploy-native-services.yml").read_text(encoding="utf-8")
    plays = yaml.safe_load(text)
    (tasks,) = [play["tasks"] for play in plays if play.get("hosts") == "npu"]
    included = [task.get("ansible.builtin.include_role", {}).get("name") for task in tasks]
    assert [name for name in included if name] == ["python_interpreter", "npu-worker"]
    interpreter, worker = included.index("python_interpreter"), included.index("npu-worker")
    (packages,) = [
        at for at, task in enumerate(tasks) if task.get("apt", {}).get("name") == "{{ python_interpreter_packages }}"
    ]
    assert interpreter < packages < worker, "the worker's builds need the interpreter and its headers first"
    role = tasks[worker]
    assert role["ansible.builtin.include_role"] == {"name": "npu-worker", "apply": {"tags": ["npu"]}}
    assert role["vars"]["host_roles_known"] is False, "the role's wrong-node clean-up must remove nothing here"
    assert role["vars"]["npu_retire_legacy_dirs"] is False, "nor may its legacy clean-up"
    assert "autobot-npu-worker.service" not in text and "autobot-ai-stack.service" not in text


def test_the_native_playbook_copies_source_only_and_from_a_path_it_can_read() -> None:
    """``synchronize`` runs no shell, so ``${...}`` in ``src`` stays as written; settings, keys and data stay behind."""
    text = (_ROOT / _ANSIBLE / "playbooks" / "deploy-native-services.yml").read_text(encoding="utf-8")
    copies = [task["synchronize"] for play in yaml.safe_load(text) for task in play["tasks"] if "synchronize" in task]
    assert len(copies) == 3, "the sweep no longer finds the source copies"
    assert {copy["src"] for copy in copies} == {"{{ controller_src_root }}/"}
    left_out = {"--exclude=.git", "--exclude=data", "--exclude=.env", "--exclude=*.env", "--exclude=.env.*"}
    left_out |= {"--exclude=/config/settings.json", "--exclude=/config/*.yaml", "--exclude=service-keys"}
    left_out |= {"--exclude=.slm_keys", "--exclude=*.pem", "--exclude=*.key", "--exclude=*.db", "--exclude=*.sqlite*"}
    for copy in copies:
        assert left_out <= set(copy["rsync_opts"])


def test_the_browser_server_finds_its_packages_before_it_starts() -> None:
    """``require`` looks beside ``playwright-server.js``; a global install is not found."""
    text = (_ROOT / _ANSIBLE / "playbooks" / "deploy-native-services.yml").read_text(encoding="utf-8")
    (tasks,) = [play["tasks"] for play in yaml.safe_load(text) if play.get("hosts") == "browser"]
    names = [task["name"] for task in tasks]
    (packages,) = [at for at, task in enumerate(tasks) if "npm" in task]
    assert tasks[packages]["npm"]["path"] == "{{ deployed_src_root }}/autobot-browser-worker"
    (copied,) = [at for at, task in enumerate(tasks) if "synchronize" in task]
    (browser,) = [at for at, task in enumerate(tasks) if "playwright install" in str(task.get("command"))]
    assert copied < packages < browser < names.index("Start browser services")


def test_a_tagged_run_prepares_only_the_hosts_of_that_group() -> None:
    """The preparation play covers every host and gives folders a new owner: never fleet-wide for one tag."""
    text = (_ROOT / _ANSIBLE / "playbooks" / "deploy-native-services.yml").read_text(encoding="utf-8")
    tagged = [play for play in yaml.safe_load(text) if play.get("tags")]
    (prepare,) = [play for play in tagged if play["hosts"] == "all"]
    assert all("group_names" in task.get("when", "") for task in prepare["tasks"]), "a task runs on every host"
    others = [play for play in tagged if play is not prepare]
    assert sorted(play["hosts"] for play in others) == sorted(prepare["tags"]), "a tag names no host group"
    assert all(play["tags"] == [play["hosts"]] for play in others)
