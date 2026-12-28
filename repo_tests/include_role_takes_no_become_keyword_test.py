# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""`include_role`/`import_role` tasks must not carry `become`/`become_user` (#23202).

ansible-core rejects the keyword on a role include ("'become_user' is not a valid attribute
for a IncludeRole"), which broke every fresh SLM install and the clean-install workflow. The
play-level `become` already applies; a dynamic include takes privilege only under `apply:`.
CI has no ansible syntax-check, so this guard reads every playbook and role task file.
"""

from __future__ import annotations

import yaml
from repo_tests._paths import repo_root

#: Declared whole, so the python path filter's `autobot-slm-backend/ansible/**/*.yml` entry covers it: a bare
#: `rglob("*.yml")` under a directory reads as the root-relative glob `*.yml`, which the filter cannot cover.
_ANSIBLE_YAML = "autobot-slm-backend/ansible/**/*.yml"
_ROLE_MODULES = ("include_role", "import_role")
_FORBIDDEN = ("become", "become_user")
#: Reach floor: a walk that finds no role include has inspected nothing.
_MIN_ROLE_INCLUDES = 3


def _is_role_include(task: dict) -> bool:
    return any(str(k) == m or str(k).endswith("." + m) for k in task for m in _ROLE_MODULES)


def offenders(node: object, where: str) -> list[str]:
    """Every `where: task` that sets a forbidden keyword beside a role include."""
    found: list[str] = []
    if isinstance(node, list):
        for item in node:
            found += offenders(item, where)
    elif isinstance(node, dict):
        if _is_role_include(node):
            found += [f"{where}: {node.get('name', '?')} sets {k}" for k in _FORBIDDEN if k in node]
        for value in node.values():
            found += offenders(value, where)
    return found


def _count_includes(node: object) -> int:
    if isinstance(node, list):
        return sum(_count_includes(i) for i in node)
    if isinstance(node, dict):
        return int(_is_role_include(node)) + sum(_count_includes(v) for v in node.values())
    return 0


def _docs() -> list[tuple[str, object]]:
    root = repo_root()
    docs: list[tuple[str, object]] = []
    for path in sorted(root.glob(_ANSIBLE_YAML)):
        try:
            loaded = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
        except yaml.YAMLError:
            continue  # templated/vault files are another guard's subject
        docs += [(str(path.relative_to(root)), d) for d in loaded]
    return docs


def test_the_walk_reaches_role_includes() -> None:
    assert sum(_count_includes(d) for _, d in _docs()) >= _MIN_ROLE_INCLUDES


def test_no_role_include_sets_a_become_keyword() -> None:
    bad = [o for where, doc in _docs() for o in offenders(doc, where)]
    assert not bad, "become/become_user on a role include is rejected by ansible:\n" + "\n".join(bad)


def test_the_guard_catches_the_planted_defect() -> None:
    planted = yaml.safe_load(
        "- name: x\n  ansible.builtin.include_role: {name: r}\n  become_user: root\n"
        "- name: ok\n  ansible.builtin.include_role: {name: r, apply: {become: true}}\n"
    )
    assert len(offenders(planted, "planted")) == 1
