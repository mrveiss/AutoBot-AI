# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The consumer derivation, pinned against the REAL ansible tree (#22630).

The synthetic trees in ``ansible_secrets_consumers_test.py`` prove the scan's rules; this proves its verdicts on the
playbooks that actually run, so a role or an include added later cannot silently flip one.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parent.parent
_ANSIBLE = _BACKEND / "ansible"
_SOURCE = _BACKEND / "services" / "ansible_secrets.py"
_SPEC = importlib.util.spec_from_file_location("_ansible_secrets_real_tree", _SOURCE)
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

_NON_CONSUMERS = (
    "reboot-node.yml",
    "manage-service.yml",
    "playbooks/decommission-node.yml",
    "playbooks/remove-role.yml",
    "deploy-certificate.yml",
    "distribute-tls-certs.yml",
    "playbooks/rotate-certs.yml",
    "playbooks/patch-dependencies.yml",
    "playbooks/rollback-system-packages.yml",
)
_CONSUMERS = (
    "playbooks/update-all-nodes.yml",
    "playbooks/deploy-backend-env.yml",
    "playbooks/provision-fleet-roles.yml",
    "apply-secrets.yml",
)
# Where the scan does NOT look: a secret variable named here would be consumed without any playbook "reaching" it.
_UNREACHED = ("inventory", "docs")
_UNREACHED_FILES = ("ansible.cfg", "inventory.yml", "inventory-grafana-migration.ini")
_AUTOLOADED_DIRS = frozenset({"group_vars", "host_vars"})  # Ansible loads these at any depth, with no include
_AUTOLOADED_EXAMPLES = ("playbooks/group_vars/all.yml", "inventory/host_vars/n1.yml", "group_vars/all.yml")


def _is_unreached(path: Path) -> bool:
    """Whether Ansible can load *path* (relative to the tree) with no reference the scan would follow."""
    if path.parts[0] in _UNREACHED or path.name in _UNREACHED_FILES or bool(_AUTOLOADED_DIRS & set(path.parts)):
        return True
    if path.parts[0] == "roles":  # a role file the scan's role walk skips (an unsupported suffix) is never read
        return not _MODULE.role_file_scannable(path)
    return not path.name.endswith(_MODULE._FILE_SUFFIXES)  # a file reached by reference must be a followed kind


@pytest.mark.parametrize("playbook", _NON_CONSUMERS + _CONSUMERS)
def test_the_pinned_playbook_exists(playbook):
    assert (_ANSIBLE / playbook).is_file()


@pytest.mark.parametrize("playbook", _NON_CONSUMERS)
def test_a_playbook_that_never_reaches_a_deploy_secret_is_not_a_consumer(playbook):
    assert not _MODULE.consumes_deploy_secrets(_ANSIBLE, _ANSIBLE / playbook)


@pytest.mark.parametrize("playbook", _CONSUMERS)
def test_a_playbook_that_reaches_a_deploy_secret_is_a_consumer(playbook):
    assert _MODULE.consumes_deploy_secrets(_ANSIBLE, _ANSIBLE / playbook)


def test_the_secret_variable_names_live_only_where_a_playbook_scan_can_reach():
    """group_vars / host_vars / inventory / ansible.cfg are loaded by Ansible but never followed by the scan."""
    names = tuple(_MODULE._SECRET_TO_ANSIBLE_VAR.values())
    hits = []
    for path in sorted(_ANSIBLE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if any(name in path.read_text(encoding="utf-8", errors="replace") for name in names):
            hits.append(path.relative_to(_ANSIBLE))
    assert hits, "no file names a deploy secret: the guard is measuring nothing"
    unreached = [str(p) for p in hits if _is_unreached(p)]
    assert not unreached, f"deploy-secret variables in files no playbook scan reaches: {unreached}"


@pytest.mark.parametrize("relative", _AUTOLOADED_EXAMPLES)
def test_a_playbook_local_group_or_host_vars_file_is_one_the_scan_cannot_reach(relative):
    assert _is_unreached(Path(relative))


@pytest.mark.parametrize("relative", ("roles/tts-worker/templates/tts.env.j2", "playbooks/deploy-backend-env.yml"))
def test_a_file_a_playbook_reaches_by_reference_is_not_flagged_unreached(relative):
    assert not _is_unreached(Path(relative))


@pytest.mark.parametrize("relative", ("roles/new-worker/tasks/main.json", "roles/new-worker/files/notes.txt"))
def test_a_role_file_of_a_kind_the_scan_does_not_read_is_flagged_unreached(relative):
    assert _is_unreached(Path(relative))


@pytest.mark.parametrize("relative", ("roles/new-worker/tasks/main", "roles/new-worker/defaults/main.yml"))
def test_a_role_entry_file_the_scan_reads_is_not_flagged_unreached(relative):
    assert not _is_unreached(Path(relative))
