# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23110 and #23105: the installer and the builtin updater provision the Company OS master key and the workspaces root.

Asserts the provisioning wiring, not a live deployment (no ansible target host is available here), the same way
``secrets_root_key_provisioned_test.py`` pins ``AUTOBOT_SECRETS_ROOT_KEY``.
"""

from __future__ import annotations

import pytest
from repo_tests._paths import repo_root

ANSIBLE = repo_root() / "autobot-slm-backend/ansible"
KEY = "LLC_SECRET_MASTER_KEY"


def _text(relative: str) -> str:
    path = ANSIBLE / relative
    assert path.is_file(), f"{path} is missing -- this guard would otherwise pass vacuously"
    return path.read_text(encoding="utf-8")


def test_a_fresh_install_writes_the_key_into_the_slm_secrets_file() -> None:
    assert f"{KEY}={{{{ llc_secret_master_key }}}}" in _text("roles/slm_manager/templates/slm-secrets.env.j2")
    generated = _text("roles/slm_manager/tasks/main.yml")
    assert "llc_secret_master_key: >-" in generated and "openssl rand -base64 32" in generated


def test_an_existing_key_is_never_overwritten_by_the_back_fill() -> None:
    text = _text("roles/slm_manager/tasks/llc_secret_master_key.yml")
    add = text[text.index('name: "SLM | Add LLC_SECRET_MASTER_KEY') :]
    assert "_slm_llc_key_check.rc != 0" in add, "the add runs only when the file has no key"
    assert add.index("llc_secret_master_key | default('') | trim") < add.index(
        "openssl rand"
    ), "adopt before generating"
    assert "create: false" in add, "the back-fill never creates the file"


def test_no_value_reaches_task_output() -> None:
    for relative in (
        "roles/slm_manager/tasks/llc_secret_master_key.yml",
        "roles/backend/tasks/read_llc_secret_master_key.yml",
    ):
        text = _text(relative)
        tasks = [t for t in text.split("\n- name:")[1:] if KEY in t or "set_fact" in t]
        assert tasks and all("no_log: true" in t for t in tasks), f"{relative}: every task touching the key is no_log"


@pytest.mark.parametrize(
    "relative",
    [
        "roles/backend/tasks/main.yml",
        "roles/backend/tasks/env_only.yml",
        "roles/backend_services/tasks/main.yml",
        "playbooks/deploy-backend-env.yml",
    ],
)
def test_every_render_of_the_backend_env_reads_the_key_first(relative: str) -> None:
    assert "read_llc_secret_master_key.yml" in _text(relative), f"{relative} renders backend.env.j2 without the key"


def test_the_updater_back_fills_the_key_in_play_1() -> None:
    assert "tasks_from: llc_secret_master_key.yml" in _text("playbooks/update-all-nodes.yml")
    assert "llc_secret_master_key.yml" in _text("roles/slm_manager/tasks/main.yml")


def test_the_backend_env_carries_the_key_only_when_there_is_one_and_never_a_default_value() -> None:
    template = _text("roles/backend/templates/backend.env.j2")
    assert (
        "{% if llc_secret_master_key | default('') | length > 0 %}" in template
        and f"{KEY}={{{{ llc_secret_master_key }}}}" in template
    )
    assert 'llc_secret_master_key: ""' in _text("roles/backend/defaults/main.yml")


def test_the_workspaces_root_is_set_outside_the_install_root_and_created_by_install_and_update() -> None:
    assert "AUTOBOT_WORKSPACES_DIR=" in _text("roles/backend/templates/backend.env.j2")
    assert 'backend_workspaces_dir: "{{ backend_data_dir }}/workspaces"' in _text("roles/backend/defaults/main.yml")
    ensure = _text("roles/backend/tasks/ensure_workspaces_dir.yml")
    assert 'mode: "0700"' in ensure and "owner:" in ensure and "state: directory" in ensure
    for relative in (
        "roles/backend/tasks/main.yml",
        "roles/backend/tasks/env_only.yml",
        "playbooks/deploy-backend-env.yml",
    ):
        assert "ensure_workspaces_dir.yml" in _text(relative), f"{relative} does not create the workspaces root"
