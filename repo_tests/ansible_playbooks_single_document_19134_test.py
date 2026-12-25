# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every playbook is one YAML document (#19134).

Ansible reads a playbook as a single document and refuses a file with a second ``---``. The guards that read
playbooks use ``safe_load_all``, so ``deploy-hybrid-docker.yml`` looked fine to them and could never run.
"""

import yaml
from repo_tests._paths import repo_root

_PLAYBOOKS = repo_root() / "autobot-slm-backend/ansible/playbooks"


def documents(text: str) -> int:
    return sum(isinstance(event, yaml.DocumentStartEvent) for event in yaml.parse(text))


def test_every_playbook_is_one_document() -> None:
    counts = {p.name: documents(p.read_text(encoding="utf-8")) for p in sorted(_PLAYBOOKS.glob("*.yml"))}
    assert "deploy-hybrid-docker.yml" in counts, "the scan does not reach the playbooks"
    assert {name: count for name, count in counts.items() if count != 1} == {}


def test_a_second_document_is_counted() -> None:
    assert documents("# head\n---\n- hosts: all\n") == 1
    assert documents("---\n- hosts: all\n\n---\n- hosts: web\n") == 2
