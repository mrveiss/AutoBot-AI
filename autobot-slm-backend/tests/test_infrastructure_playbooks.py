# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Smoke test: every Infrastructure Playbooks catalog entry resolves to a real file.

Guards against the #12095 bug class — catalog ``playbook_file`` values that point at
a path which does not exist under ``ansible/`` (missing ``playbooks/`` prefix or a
renamed/removed playbook), so clicking the entry raised ``FileNotFoundError`` at
the playbook-path join in ``api/infrastructure.py`` (then on ``PLAYBOOKS_DIR``, retired in #18094 for
``_ansible_dir()``).
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
import yaml

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_ANSIBLE_DIR = _BACKEND_ROOT / "ansible"
for _p in (str(_BACKEND_ROOT), str(_BACKEND_ROOT.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _load_catalog():
    spec = importlib.util.spec_from_file_location(
        "_infra_catalog_test", _BACKEND_ROOT / "api" / "infrastructure_catalog.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return list(module.AVAILABLE_PLAYBOOKS)


_CATALOG = _load_catalog()


def test_catalog_is_non_empty():
    assert _CATALOG, "AVAILABLE_PLAYBOOKS is empty — catalog failed to load"


@pytest.mark.parametrize("playbook", _CATALOG, ids=lambda p: p.id)
def test_playbook_file_resolves_to_real_file(playbook):
    resolved = _ANSIBLE_DIR / playbook.playbook_file
    assert resolved.is_file(), (
        f"Catalog entry {playbook.id!r} points at {playbook.playbook_file!r} "
        f"which does not exist under {_ANSIBLE_DIR} (resolved: {resolved})"
    )


def test_no_entry_sets_the_redis_port():
    """An extra var beats the one home of the port, so a UI-run Redis deployment ignored the configured one (#23838)."""
    assert {p.id for p in _CATALOG} >= {"redis-stack", "setup-redis-stack"}
    assert [p.id for p in _CATALOG if "redis_port" in p.variables] == []


#: How a playbook or a role's file names another file.
_FILE_REFERENCE = re.compile(
    r"(?:import_playbook|include_tasks|import_tasks|include_vars|src|template)\s*:\s*[\"']?([^\"'\s]+\.(?:ya?ml|j2))"
)
_ROLE_MODULES = {"include_role", "import_role", "ansible.builtin.include_role", "ansible.builtin.import_role"}


def _role_name(entry) -> str:
    return str(entry.get("role") or entry.get("name") or "") if isinstance(entry, dict) else str(entry)


def _roles_run(node) -> set[str]:
    """The roles that parsed YAML runs: a play's ``roles``, a role's ``dependencies`` and role includes."""
    if isinstance(node, list):
        return set().union(*map(_roles_run, node))
    if not isinstance(node, dict):
        return set()
    names = _roles_run(list(node.values()))
    for key, value in node.items():
        if key in ("roles", "dependencies") and isinstance(value, list):
            names |= {_role_name(entry) for entry in value}
        elif key in _ROLE_MODULES:
            names.add(_role_name(value))
    return names


def _files_of(playbook_file: str) -> dict[Path, str]:
    """The playbook, the playbooks and task files it includes, and every file of the roles they run."""
    found: dict[Path, str] = {}
    pending = [(_ANSIBLE_DIR / playbook_file).resolve()]
    while pending:
        path = pending.pop()
        if path in found or not path.is_file():
            continue
        text = found[path] = path.read_text(encoding="utf-8", errors="replace")
        for name in _FILE_REFERENCE.findall(text):
            pending += [(base / name).resolve() for base in (path.parent, _ANSIBLE_DIR, _ANSIBLE_DIR / "templates")]
        if path.suffix in (".yml", ".yaml"):
            roles = [_ANSIBLE_DIR / "roles" / name for name in _roles_run(list(yaml.safe_load_all(text))) if name]
            pending += [file.resolve() for role in roles if role.is_dir() for file in role.rglob("*") if file.is_file()]
    return found


#: Ansible fields whose value is an expression without braces.
_CONDITION = re.compile(r"(\s*(?:- )?)(?:when|that|until|changed_when|failed_when|loop|var)\s*:(.*)")
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_NO_READER = re.compile(r"\s*(?:#|(?:- )?(?:name|register)\s*:)")


def _conditions(lines: list[str]) -> list[str]:
    """The values of the expression fields, with the list or the folded lines below each."""
    found: list[str] = []
    indent: int | None = None
    for line in lines:
        own = len(line) - len(line.lstrip())
        if match := _CONDITION.match(line):
            indent = len(match[1])
            found.append(match[2])
        elif indent is not None and (own > indent or (own == indent and line.lstrip().startswith("- "))):
            found.append(line)
        elif line.strip():
            indent = None
    return found


def _is_read(variable: str, texts) -> bool:
    """Whether an expression uses *variable*: Jinja, or a field such as ``when``; a name or a comment does not count."""
    use = re.compile(rf"\b{re.escape(variable)}\b(?!\s*:)")
    for text in texts:
        lines = [line.split(" #")[0] for line in text.splitlines() if not _NO_READER.match(line)]
        if any(use.search(part) for part in _JINJA.findall("\n".join(lines)) + _conditions(lines)):
            return True
    return False


@pytest.mark.parametrize("playbook", [p for p in _CATALOG if p.variables], ids=lambda p: p.id)
def test_every_catalog_variable_is_read_by_its_playbook(playbook):
    """The page shows these as the run's settings; one that nothing reads promises an effect it has not (#23883)."""
    texts = _files_of(playbook.playbook_file).values()
    assert [name for name in playbook.variables if not _is_read(name, texts)] == []


def test_the_redis_memory_limit_has_one_name_and_no_catalog_default():
    texts = _files_of("setup-redis-stack.yml").values()
    assert _is_read("redis_memory_limit", texts) and _is_read("redis_maxmemory_policy", texts)
    assert not _is_read("redis_maxmemory", texts)
    # A value here is an extra var, which beats the inventory's own limit.
    assert [p.id for p in _CATALOG if {"redis_memory_limit", "redis_maxmemory"} & set(p.variables)] == []


def test_a_role_that_is_only_mentioned_is_not_run():
    plays = yaml.safe_load(
        "- hosts: [redis]\n  roles: [common, {role: monitoring}]\n  tasks:\n  - include_role: {name: npu}"
    )
    assert _roles_run(plays) == {"common", "monitoring", "npu"}


def test_setting_a_variable_is_not_reading_it():
    assert not _is_read("limit", ["limit: 4gb  # not {{ limit }}\n# {{ limit }}\n- name: limit\n  register: limit\n"])
    assert _is_read("limit", ["maxmemory {{ limit }}\n"]) and _is_read("limit", ["when: limit == 1\n"])
    assert _is_read("limit", ["  when:\n    - ready\n    - limit == 1\n"]) and _is_read(
        "limit", ["{{ a\n | default(limit) }}"]
    )


def test_mentioning_a_variable_in_a_message_is_not_reading_it():
    assert not _is_read("limit", ['msg: "limit is unused"\n', "  when: ready\n  msg: limit is unused\n"])
    assert _is_read("limit", ['msg: "the limit is {{ limit }}"\n'])


def test_no_entry_overrides_a_value_the_inventory_or_the_role_holds():
    """An extra var beats both, so a run from the page ignored the port or the timeout the operator had set."""
    held_elsewhere = {"prometheus_port", "grafana_port", "postgresql_port", "reboot_timeout"}
    assert {p.id for p in _CATALOG} >= {"monitoring-stack", "postgresql-db", "reboot-node"}
    assert {p.id: held_elsewhere & set(p.variables) for p in _CATALOG if held_elsewhere & set(p.variables)} == {}


def test_the_user_frontend_is_served_on_the_configured_port():
    from autobot_shared.ssot_config import config

    entry = next(p for p in _CATALOG if p.id == "setup-user-frontend")
    assert entry.variables == {"frontend_tls_port": config.tls.frontend_tls_port}


def test_setup_ai_stack_provisions_chromadb_on_the_ssot_port():
    # #19321: the catalog passed `-e chromadb_port=8080` -- the AI-stack's own port -- which beats the
    # playbook's 8100, so a UI-run "Setup AI Stack Node" put ChromaDB where no client dials it.
    from autobot_shared.ssot_config import config

    entry = next(p for p in _CATALOG if p.id == "setup-ai-stack")
    assert entry.variables["chromadb_port"] == config.port.chromadb


def test_the_transcriber_restore_entry_asks_first():
    """#24151: a restore runs only when a person starts it, names the node and the backup, and confirms."""
    (entry,) = [p for p in _CATALOG if p.id == "restore-transcriber-store"]
    assert entry.playbook_file == "restore-transcriber-store.yml"
    assert entry.variables == {"target_host": "", "backup_path": ""}
    assert entry.requires_confirmation is True
