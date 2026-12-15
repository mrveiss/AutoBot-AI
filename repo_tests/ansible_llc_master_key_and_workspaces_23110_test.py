# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23110 and #23105: the installer and the builtin updater provision the Company OS master key and the workspaces root.

Asserts the provisioning wiring, not a live deployment (no ansible target host is available here), the same way
``secrets_root_key_provisioned_test.py`` pins ``AUTOBOT_SECRETS_ROOT_KEY``.
"""

from __future__ import annotations

import re
import subprocess

import pytest
from repo_tests._paths import repo_root

ANSIBLE = repo_root() / "autobot-slm-backend/ansible"
KEY = "LLC_SECRET_MASTER_KEY"


def _text(relative: str) -> str:
    path = ANSIBLE / relative
    assert path.is_file(), f"{path} is missing -- this guard would otherwise pass vacuously"
    return path.read_text(encoding="utf-8")


# --- the detectors, as predicates with a should-trip and a should-not-trip fixture each ------------------------------

_READ = "read_llc_secret_master_key.yml"


def reads_key_before_every_render(text: str) -> bool:
    """The key include comes before the first render of the backend env template, and both exist."""
    reads = [m.start() for m in re.finditer(re.escape(_READ), text)]
    renders = [m.start() for m in re.finditer(r"src:\s*\S*backend\.env\.j2", text)]
    return bool(reads) and (not renders or min(reads) < min(renders))


def every_key_task_is_no_log(text: str) -> bool:
    """Every task that touches the key, or sets a fact, carries ``no_log: true``."""
    tasks = [t for t in text.split("\n- name:")[1:] if KEY in t or "set_fact" in t]
    return bool(tasks) and all("no_log: true" in t for t in tasks)


def adopts_before_generating(add_task: str) -> bool:
    """The add task runs only without a key, never creates the file, and adopts a value before it generates one."""
    return (
        "_slm_llc_key_check.rc != 0" in add_task
        and "create: false" in add_task
        and add_task.index("llc_secret_master_key | default('') | trim") < add_task.index("openssl rand")
    )


def reads_on_the_slm_host(text: str) -> bool:
    """The privileged read is delegated to the SLM host, once, not run on whichever node renders the env."""
    return "delegate_to: localhost" in text and "run_once: true" in text


def test_the_render_order_detector_trips_on_a_late_read_and_passes_an_early_one() -> None:
    early = f"- include_tasks: {_READ}\n- template:\n    src: backend.env.j2\n"
    late = f"- template:\n    src: backend.env.j2\n- include_tasks: {_READ}\n"
    assert reads_key_before_every_render(early)
    assert not reads_key_before_every_render(late), "a read after the render is the gap"
    assert not reads_key_before_every_render("- template:\n    src: backend.env.j2\n"), "no read at all"


def test_the_no_log_detector_trips_on_a_task_that_leaks_and_passes_one_that_does_not() -> None:
    quiet = f"\n- name: read\n  cmd: grep {KEY}\n  no_log: true\n"
    leaky = f"\n- name: read\n  cmd: grep {KEY}\n"
    assert every_key_task_is_no_log(quiet) and not every_key_task_is_no_log(leaky)
    assert not every_key_task_is_no_log("\n- name: nothing about the key\n"), "no task checked is not a pass"


def test_the_never_overwrite_detector_trips_on_generate_first_and_passes_adopt_first() -> None:
    adopt_first = "_slm_llc_key_check.rc != 0 create: false llc_secret_master_key | default('') | trim openssl rand"
    generate_first = "_slm_llc_key_check.rc != 0 create: false openssl rand llc_secret_master_key | default('') | trim"
    assert adopts_before_generating(adopt_first)
    assert not adopts_before_generating(generate_first)
    assert not adopts_before_generating(adopt_first.replace("_slm_llc_key_check.rc != 0 ", ""))


def test_the_slm_host_detector_trips_on_a_local_read_and_passes_a_delegated_one() -> None:
    assert reads_on_the_slm_host("delegate_to: localhost\nrun_once: true\n")
    assert not reads_on_the_slm_host("ansible.builtin.shell:\n  cmd: grep KEY file\n")


def _present(line: str, tmp_path) -> bool:
    """Whether the back-fill's own presence probe reads *line* as a file that already has a non-empty key."""
    text = _text("roles/slm_manager/tasks/llc_secret_master_key.yml")
    probe = next(ln.strip() for ln in text.splitlines() if ln.strip().startswith("grep -Eq"))
    secrets = tmp_path / "slm-secrets.env"
    secrets.write_text(line + "\n", encoding="utf-8")
    return subprocess.run(["bash", "-c", f'{probe} "$1"', "probe", str(secrets)], check=False).returncode == 0


@pytest.mark.parametrize(
    "line, present",
    [
        ("LLC_SECRET_MASTER_KEY=abc", True),
        ('LLC_SECRET_MASTER_KEY="abc"', True),
        ("export LLC_SECRET_MASTER_KEY='abc'", True),
        ('LLC_SECRET_MASTER_KEY=" abc"', True),  # a quoted key that starts with whitespace is still a key
        ("LLC_SECRET_MASTER_KEY=", False),
        ('LLC_SECRET_MASTER_KEY=""', False),
        ("LLC_SECRET_MASTER_KEY=''", False),
        ("OTHER=abc", False),
    ],
)
def test_the_back_fill_presence_probe_keeps_every_non_empty_key_and_only_those(line, present, tmp_path) -> None:
    assert _present(line, tmp_path) is present


def test_a_fresh_install_writes_the_key_into_the_slm_secrets_file() -> None:
    assert f"{KEY}={{{{ llc_secret_master_key }}}}" in _text("roles/slm_manager/templates/slm-secrets.env.j2")
    generated = _text("roles/slm_manager/tasks/main.yml")
    assert "llc_secret_master_key: >-" in generated and "openssl rand -base64 32" in generated


def test_an_existing_key_is_never_overwritten_by_the_back_fill() -> None:
    text = _text("roles/slm_manager/tasks/llc_secret_master_key.yml")
    add = text[text.index('name: "SLM | Add LLC_SECRET_MASTER_KEY') :]
    assert adopts_before_generating(add), "the add runs only without a key, adopts before generating, never creates"


def test_no_value_reaches_task_output() -> None:
    for relative in (
        "roles/slm_manager/tasks/llc_secret_master_key.yml",
        "roles/backend/tasks/read_llc_secret_master_key.yml",
    ):
        assert every_key_task_is_no_log(_text(relative)), f"{relative}: every task touching the key is no_log"


def test_the_backend_key_read_is_made_on_the_slm_host() -> None:
    reader = _text("roles/backend/tasks/read_llc_secret_master_key.yml")
    assert reads_on_the_slm_host(reader)
    assert "stdout_lines" in reader and "| last" in reader, "the last assignment wins, never several lines joined"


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
    assert reads_key_before_every_render(_text(relative)), f"{relative} renders backend.env.j2 before reading the key"


def test_the_updater_back_fills_the_key_in_play_1() -> None:
    assert "tasks_from: llc_secret_master_key.yml" in _text("playbooks/update-all-nodes.yml")
    assert "llc_secret_master_key.yml" in _text("roles/slm_manager/tasks/main.yml")


def test_the_backend_env_carries_the_key_only_when_there_is_one_and_never_a_default_value() -> None:
    template = _text("roles/backend/templates/backend.env.j2")
    assert (
        "{% if llc_secret_master_key | default('') | length > 0 %}" in template
        and f"{KEY}={{{{ llc_secret_master_key | quote }}}}" in template  # quoted: EnvironmentFile keeps whitespace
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


def test_a_conflicting_operator_and_backend_env_master_key_stops_the_run_without_logging_either() -> None:
    text = _text("roles/slm_manager/tasks/llc_secret_master_key.yml")
    compare = text[text.index('name: "SLM | Compare the operator') : text.index('name: "SLM | Refuse two different')]
    assert "no_log: true" in compare and "_llc_key_operator != _llc_key_backend_env" in compare
    assert "ansible.builtin.fail" in text[text.index('name: "SLM | Refuse two different') :]


# --- docker: the same two provisioning gaps ---------------------------------------------------------------------

_DOCKER = repo_root() / "docker"


def _docker(name: str) -> str:
    path = _DOCKER / name
    assert path.is_file(), f"{path} is missing -- this guard would otherwise pass vacuously"
    return path.read_text(encoding="utf-8")


def test_docker_generates_the_master_key_once_and_never_overwrites_it() -> None:
    assert "ensure_secret LLC_SECRET_MASTER_KEY b64_32" in _docker("generate-secrets.sh")
    assert 'grep -q "^${key}="' in _docker("generate-secrets.sh"), "ensure_secret keeps an existing value"
    assert "ensure_key _GEN_LLC_SECRET_MASTER_KEY gen_b64_32" in _docker("secrets-init.sh")
    assert 'grep -q "^${key}="' in _docker("secrets-init.sh"), "ensure_key reuses an existing value"


def test_docker_exports_the_master_key_to_the_backend_with_an_operator_value_winning() -> None:
    text = _docker("with-secrets.sh")
    assert '"${LLC_SECRET_MASTER_KEY:=${_GEN_LLC_SECRET_MASTER_KEY:-}}"' in text
    assert "LLC_SECRET_MASTER_KEY AUTOBOT_PROMETHEUS_SCRAPE_TOKEN" in text, "exported with the other secrets"


def test_docker_compose_gives_backend_and_worker_a_workspaces_volume_outside_the_app_root() -> None:
    compose = (repo_root() / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count("AUTOBOT_WORKSPACES_DIR=${AUTOBOT_WORKSPACES_DIR:-/var/lib/autobot-workspaces}") == 2
    assert compose.count("backend_workspaces:${AUTOBOT_WORKSPACES_DIR:-/var/lib/autobot-workspaces}") == 2
    assert (
        compose.count("- LLC_SECRET_MASTER_KEY=${LLC_SECRET_MASTER_KEY:-}") == 2
    ), "a pinned key reaches both services"
    assert 'AUTOBOT_WORKSPACES_DIR: "${AUTOBOT_WORKSPACES_DIR:-/var/lib/autobot-workspaces}"' in compose
    assert "\n  backend_workspaces:\n" in compose, "the named volume is declared"
    dockerfile = _docker("backend/Dockerfile")
    assert 'mkdir -p -m 0700 "${AUTOBOT_WORKSPACES_DIR}"' in dockerfile
    assert "ARG AUTOBOT_WORKSPACES_DIR=/var/lib/autobot-workspaces" in dockerfile
