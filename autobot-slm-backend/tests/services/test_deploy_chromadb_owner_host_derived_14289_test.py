# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A single-role redeploy must not claim chromadb ownership from target_roles
(#14289).

Four code paths reach `ansible/deploy.yml`:

- `services/playbook_executor.py::execute_playbook` -- builds a temp inventory
  and symlinks `inventory/group_vars/` beside it, so `role_redis_active` /
  `role_ai_stack_active` resolve from `inventory/group_vars/all.yml`.
- `api/setup_wizard.py::_generate_dynamic_inventory` -- since #14287, also
  links `group_vars/` the same way.
- `services/deployment.py::_execute_ansible_playbook` and
  `services/blue_green.py::_deploy_roles_to_node` -- since #15348, run with an
  inventory naming the one host and `group_vars/` linked beside it
  and the host's roles in it (`services/deploy_inventory.py`). Before, a bare
  `-i {host},` string, which gives Ansible no directory to find `group_vars/`
  in, forced deploy.yml to load the file itself.

`deploy.yml` is the one file they all converge on. The pre-fix bug was a play-level
`vars:` entry that recomputed `chromadb_service_owner` from `target_roles`
(what THIS run was asked to deploy) instead of the shared `role_redis_active`
/ `role_ai_stack_active` facts (what is actually installed on the host) --
Ansible play vars outrank `group_vars`, so a `target_roles=ai-stack` redeploy
against an already-combined host reclaimed the unit from redis on every run
(#4090's outage verbatim).

The invariant these guard: `deploy.yml` resolves ownership from host state, out
of the one definition in group_vars, and never outranks it. That every caller
hands it an inventory which finds group_vars is asserted where the callers are:
`test_deploy_real_inventory_15348.py` and `test_temp_inventory_group_vars_19202.py`.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_ANSIBLE = Path(__file__).resolve().parents[2] / "ansible"
_DEPLOY = _ANSIBLE / "deploy.yml"


def _deploy_plays() -> list[dict]:
    docs = yaml.safe_load(_DEPLOY.read_text(encoding="utf-8"))
    assert isinstance(docs, list) and docs, "deploy.yml did not parse to a play list"
    return docs


class _TagTolerantLoader(yaml.SafeLoader):
    """Reads the keys of a vars file whatever Ansible tags its values carry."""


_TagTolerantLoader.add_multi_constructor("!", lambda _loader, _suffix, _node: None)


def _keys(path: Path) -> set[str]:
    return set(yaml.load(path.read_text(encoding="utf-8"), Loader=_TagTolerantLoader) or {})  # noqa: S506


def _role_default_keys() -> set[str]:
    found = {key for path in sorted(_ANSIBLE.glob("roles/*/defaults/main.yml")) for key in _keys(path)}
    assert "chromadb_service_owner" in found, "the role defaults were not read"
    return found


def _overridden_defaults(vars_files: list[str]) -> set[str]:
    """Role defaults that a play loading *vars_files* would silently outrank."""
    return {key for entry in vars_files for key in _keys(_ANSIBLE / entry)} & _role_default_keys()


def test_deploy_yml_loads_no_variables_file_that_outranks_a_role_default():
    """#18516: ``vars_files`` outranks inventory values too, so a colliding key could not be set per host or group."""
    vars_files = [str(entry) for play in _deploy_plays() for entry in play.get("vars_files") or []]
    assert _overridden_defaults(vars_files) == set()


def test_loading_the_whole_group_vars_file_would_be_caught():
    """The load deploy.yml carried until #15348 collides, so the check above can fail."""
    assert "chromadb_service_owner" in _overridden_defaults(["inventory/group_vars/all.yml"])


def test_deploy_yml_does_not_re_derive_ownership_in_its_own_vars_block():
    """The #14289 regression itself: a play `vars:` entry for
    chromadb_service_owner outranks the correctly-derived facts, wherever they
    come from (group_vars or vars_files)."""
    play_vars = {key for play in _deploy_plays() for key in play.get("vars") or {}}
    assert "chromadb_service_owner" not in play_vars, (
        "deploy.yml re-derives chromadb_service_owner in its own play vars: block -- "
        "this always outranks the host-derived facts and was the #14289 bug"
    )


def test_no_chromadb_owner_derivation_anywhere_reads_target_roles_or_role_list():
    """The invariant, not today's specific spelling: a unit shared by two
    roles may only be claimed from facts ABOUT THE HOST
    (role_redis_active / role_ai_stack_active), never from target_roles or
    role_list -- the caller's list of roles to run THIS pass, which says
    nothing about what is already installed on the host.

    Scans every ansible YAML file rather than just deploy.yml, so a future
    reintroduction anywhere in the tree (a new playbook, a role default, a
    second override) is caught the same way.
    """
    offenders: list[str] = []
    for path in _ANSIBLE.rglob("*.yml"):
        for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            line = raw_line.split("#", 1)[0]
            if "chromadb_service_owner" not in line or ":" not in line:
                continue
            key = line.split(":", 1)[0].strip()
            if key != "chromadb_service_owner":
                continue
            if re.search(r"\btarget_roles\b|\brole_list\b", line):
                offenders.append(f"{path.relative_to(_ANSIBLE)}:{lineno}: {line.strip()}")
    assert not offenders, "chromadb_service_owner derived from the caller's role list, not host state: " + "; ".join(
        offenders
    )


def test_the_single_definition_derives_ownership_from_host_state():
    """group_vars/all.yml is the one place `chromadb_service_owner` is derived (#14678;
    single-source guard: `tools/lint/check_role_facts_single_source.py`)."""
    canonical = _ANSIBLE / "inventory" / "group_vars" / "all.yml"
    owner_line = next(
        ln for ln in canonical.read_text(encoding="utf-8").splitlines() if ln.startswith("chromadb_service_owner:")
    )
    assert "role_redis_active" in owner_line, f"{canonical} no longer derives ownership from host state"
