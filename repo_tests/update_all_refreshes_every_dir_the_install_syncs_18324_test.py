# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""update-all must refresh every code_source directory the fresh-install role syncs (#18324).

The backend role's ``main.yml`` is the fresh-install path; ``update-all-nodes.yml``
pulls that role only through ``tasks_from`` files. A directory synced solely from
``main.yml`` is therefore refreshed once, at provision, and then frozen: the
deployed ``docs/`` was 40 commits stale that way. This guard reads both sides, so
the next directory added to the role without an update path fails here instead
of on a host.
"""

import re
from typing import Any, Iterator

import yaml
from repo_tests._paths import repo_root

_ANSIBLE = repo_root() / "autobot-slm-backend" / "ansible"
_ROLE_TASKS = _ANSIBLE / "roles" / "backend" / "tasks"
_PLAYBOOK = _ANSIBLE / "playbooks" / "update-all-nodes.yml"

_SRC = re.compile(r'src:\s*"\{\{\s*code_source_dir\s*\}\}/([A-Za-z0-9_.-]+)/')
_INCLUDE_LOCAL = re.compile(r"include_tasks:\s*(?:file:\s*)?([A-Za-z0-9_.-]+\.yml)")
_TASKS_FROM = re.compile(r"tasks_from:\s*([A-Za-z0-9_.-]+?)(?:\.yml)?\s*$", re.M)
_BACKEND_ROLE_BLOCK = re.compile(r"name:\s*backend\s*\n\s*tasks_from:\s*([A-Za-z0-9_.-]+?)(?:\.yml)?\s*$", re.M)


_UNPACKED = re.compile(r"\{\{\s*deploy_tmp\s*\}\}/([\w-]+)\.tar\.gz")


def _mappings(node: Any) -> Iterator[dict]:
    """Every mapping in *node*, tasks in nested blocks included."""
    if isinstance(node, dict):
        yield node
    for child in node.values() if isinstance(node, dict) else node if isinstance(node, list) else ():
        yield from _mappings(child)


def _unpacked_on_backends(playbook: str) -> set[str]:
    """Top-level dirs of the archives that a task unpacks on the backend machines.

    Only an ``unarchive`` task brings code to a machine. The clean-up tasks name the same directories as the source
    they compare with, and they copy nothing (#19777).
    """
    mappings = list(_mappings(yaml.safe_load(playbook)))
    # ``{ name: backend, path: autobot-backend/ }``: what the pre-flight packs into ``<name>.tar.gz``
    archives = (entry for entry in mappings if entry.keys() == {"name", "path"})
    packed = {entry["name"]: {part.strip("/") for part in str(entry["path"]).split()} for entry in archives}
    found: set[str] = set()
    for task in mappings:
        unpack = task.get("ansible.builtin.unarchive", task.get("unarchive"))
        if isinstance(unpack, dict) and "'backend' in group_names" in str(task.get("when", "")):
            for name in _UNPACKED.findall(str(unpack.get("src", ""))):
                found |= packed.get(name, set())
    return found


def _fresh_install_dirs() -> set[str]:
    """Top-level code_source dirs synced by main.yml and the files it includes."""
    main = (_ROLE_TASKS / "main.yml").read_text(encoding="utf-8")
    texts = [main] + [
        (_ROLE_TASKS / name).read_text(encoding="utf-8")
        for name in _INCLUDE_LOCAL.findall(main)
        if (_ROLE_TASKS / name).is_file()
    ]
    return {d for text in texts for d in _SRC.findall(text)}


def _update_all_dirs() -> set[str]:
    """Top-level dirs update-all brings to a backend: from its archives, and through backend tasks_from files."""
    playbook = _PLAYBOOK.read_text(encoding="utf-8")
    texts = [playbook]
    for name in _BACKEND_ROLE_BLOCK.findall(playbook):
        path = _ROLE_TASKS / f"{name}.yml"
        if path.is_file():
            texts.append(path.read_text(encoding="utf-8"))
    return _unpacked_on_backends(playbook) | {d for text in texts for d in _SRC.findall(text)}


def test_the_fresh_install_role_syncs_docs():
    """Control: the extractor sees the directory this issue is about."""
    assert "docs" in _fresh_install_dirs()


def test_the_extractors_see_something_on_both_sides():
    assert len(_fresh_install_dirs()) >= 3
    assert len(_update_all_dirs()) >= 3


def test_update_all_refreshes_every_dir_the_fresh_install_role_syncs():
    missing = sorted(_fresh_install_dirs() - _update_all_dirs())
    assert not missing, (
        f"directories synced from code_source on a fresh install but never on update-all: {missing}. "
        "Pull the role's sync through a tasks_from file (#18324)."
    )


def test_src_detector_has_a_contrast_pair():
    """Positive and negative fixture for the extractor itself (#18324)."""
    assert _SRC.findall('src: "{{ code_source_dir }}/covered/"') == ["covered"]
    assert not _SRC.findall('src: "{{ other_source_dir }}/uncovered/"')


_PLAYBOOK_TEXT = """
- hosts: all
  tasks:
    - name: pack
      shell: archive
      loop:
        - {{ name: backend, path: autobot-backend/ }}
        # - {{ name: docs, path: docs/ }}
        - {{ name: shared, path: "autobot_shared/ .python-version" }}
    - name: step
      {task}
      when: "'{group}' in group_names"
"""
_UNPACK = "unarchive: {src: '{{ deploy_tmp }}/shared.tar.gz', dest: /srv}"
_CLEAN_UP = (
    "include_tasks: sync_deletions.yml\n      vars: {sync_deletions_source_dir: '{{ code_source_dir }}/autobot_shared'}"
)


def test_only_a_task_that_unpacks_on_a_backend_counts():
    """#19777: a directory that update-all only cleans up is not refreshed by it."""

    def dirs(task: str, group: str = "backend") -> set[str]:
        return _unpacked_on_backends(_PLAYBOOK_TEXT.format(task=task, group=group))

    assert dirs(_UNPACK) == {"autobot_shared", ".python-version"}
    assert dirs(_UNPACK.replace("shared.", "docs.")) == set(), "an archive that is commented out is not packed"
    assert dirs(_CLEAN_UP) == set()
    assert dirs(_UNPACK, group="frontend") == set()
