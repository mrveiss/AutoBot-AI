# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16310: the deletion wiring and the npu_workers cleanup reach the hosts they are for.

Split from ``sync_deletions_ansible_wiring_16310_test.py`` (#20820), which pins the
order and structure of the deletion tasks. Held here: which playbook runs them.
"""

from __future__ import annotations

import pytest
import yaml
from repo_tests.sync_deletions_ansible_wiring_16310_test import (
    _ANSIBLE_ROOT,
    _UPDATE_ALL_PLAYBOOK,
    _flatten,
    _includes_sync_deletions,
    _index_of,
    _load_tasks,
)

# --------------------------------------------------------------------------
# AC4 regression: the nested npu_workers.yaml duplicate cleanup
#
# Dropped entirely by the cf2a08f1e ansible-native redesign (deletion moved
# from Python-applies to Ansible-applies, and this AC's cleanup had no new
# home). Re-delivered as roles/backend/tasks/npu_workers_cleanup.yml,
# checksum-gated so a host where the nested and canonical copies have since
# diverged is left alone and reported rather than silently losing data.
#
# #16310 review round 6: split out of main.yml into its own task file so it
# can ALSO be applied via `include_role: {name: backend, tasks_from:
# npu_workers_cleanup}` from update-all-nodes.yml PLAY 2 -- the update path
# never runs main.yml (see test_provisioning_playbooks_run_the_role_in_full
# and test_npu_workers_cleanup_is_delivered_on_the_update_path below).
# --------------------------------------------------------------------------

_BACKEND_MAIN = "roles/backend/tasks/main.yml"
_NPU_CLEANUP_FILE = "roles/backend/tasks/npu_workers_cleanup.yml"
_NPU_NESTED_PATH = "{{ backend_code_dir }}/autobot-backend/config/npu_workers.yaml"
_NPU_CANONICAL_PATH = "{{ backend_code_dir }}/config/npu_workers.yaml"


def _backend_tasks() -> list[dict]:
    return _flatten(_load_tasks(_BACKEND_MAIN))


def _npu_cleanup_tasks() -> list[dict]:
    return _flatten(_load_tasks(_NPU_CLEANUP_FILE))


def _npu_task(name_substring: str) -> dict:
    tasks = _npu_cleanup_tasks()
    idx = _index_of(tasks, lambda t: name_substring in str(t.get("name", "")))
    assert idx != -1, f"{_NPU_CLEANUP_FILE}: no task with {name_substring!r} in its name"
    return tasks[idx]


def _when_text(task: dict) -> str:
    when = task.get("when", "")
    return " ".join(when) if isinstance(when, list) else str(when)


def test_npu_workers_cleanup_is_included_right_after_the_deletion_task_in_main_yml() -> None:
    """Provisioning path: main.yml includes npu_workers_cleanup.yml right
    after the #16310 deletion task -- not a separate step an operator has to
    remember to run."""
    tasks = _backend_tasks()
    delete_index = _index_of(tasks, _includes_sync_deletions)
    assert delete_index != -1, f"{_BACKEND_MAIN}: sync_deletions include not found"

    def _includes_npu_cleanup(task: dict) -> bool:
        target = task.get("ansible.builtin.include_tasks") or task.get("include_tasks")
        return (target.get("file") if isinstance(target, dict) else target) == "npu_workers_cleanup.yml"  # #20941

    remove_index = _index_of(tasks[delete_index:], _includes_npu_cleanup)
    assert remove_index != -1, f"{_BACKEND_MAIN}: no npu_workers_cleanup.yml include after sync_deletions"
    assert remove_index > 0


def test_npu_workers_cleanup_is_delivered_on_the_update_path() -> None:
    """#16310 review round 6, item 2: AC4 must be reachable from PLAY 2 via
    the #12959 `include_role ... tasks_from` contract, not only from
    main.yml (provisioning)."""
    plays = yaml.safe_load((_ANSIBLE_ROOT / _UPDATE_ALL_PLAYBOOK).read_text(encoding="utf-8"))
    tasks = _flatten(plays)

    def _is_npu_cleanup_include_role(task: dict) -> bool:
        include = task.get("ansible.builtin.include_role") or task.get("include_role")
        return (
            isinstance(include, dict)
            and include.get("name") == "backend"
            and include.get("tasks_from") == "npu_workers_cleanup"
        )

    backend_sync_index = _index_of(
        tasks, lambda t: "[PLAY 2] Backend | Deploy autobot-backend" in str(t.get("name", ""))
    )
    assert backend_sync_index != -1, f"{_UPDATE_ALL_PLAYBOOK}: PLAY 2 backend sync task not found"

    cleanup_index = _index_of(tasks[backend_sync_index:], _is_npu_cleanup_include_role)
    assert cleanup_index != -1, (
        f"{_UPDATE_ALL_PLAYBOOK}: no `include_role: {{name: backend, tasks_from: npu_workers_cleanup}}` "
        "after the PLAY 2 backend sync -- AC4 is inert on every host updated through the builtin updater"
    )
    assert cleanup_index > 0


def test_npu_workers_cleanup_stats_both_files_with_a_checksum_first() -> None:
    nested_stat = _npu_task("Stat nested legacy npu_workers.yaml duplicate")
    canonical_stat = _npu_task("Stat canonical npu_workers.yaml")
    checks = (
        (nested_stat, "_npu_legacy_nested_stat", _NPU_NESTED_PATH),
        (canonical_stat, "_npu_legacy_canonical_stat", _NPU_CANONICAL_PATH),
    )
    for task, register, path in checks:
        stat_args = task.get("ansible.builtin.stat", {})
        assert stat_args.get("checksum_algorithm") == "sha256", f"{task.get('name')}: must compute a checksum"
        assert stat_args.get("path") == path
        assert task.get("register") == register


def test_npu_workers_cleanup_removal_is_gated_on_matching_checksums() -> None:
    """Removed ONLY while byte-identical to the canonical file -- a
    diverged nested copy (e.g. an operator recovered live state from it)
    must survive, never be silently deleted or overwritten."""
    remove = _npu_task("Remove nested npu_workers.yaml duplicate")
    when_text = _when_text(remove)
    assert "_npu_legacy_nested_stat.stat.exists" in when_text
    assert "_npu_legacy_canonical_stat.stat.exists" in when_text
    assert "_npu_legacy_nested_stat.stat.checksum == _npu_legacy_canonical_stat.stat.checksum" in when_text

    file_args = remove.get("ansible.builtin.file", {})
    assert file_args.get("state") == "absent"
    assert file_args.get("path") == _NPU_NESTED_PATH


def test_npu_workers_cleanup_reports_instead_of_deleting_on_a_mismatch() -> None:
    """The mismatch branch must never call ansible.builtin.file: state=absent
    -- reporting and refusing is the whole point of the checksum gate."""
    refuse = _npu_task("REFUSING to remove nested npu_workers.yaml")
    assert "ansible.builtin.file" not in refuse, "the mismatch branch must not delete anything"
    assert "ansible.builtin.debug" in refuse

    when_text = _when_text(refuse)
    assert "_npu_legacy_nested_stat.stat.exists" in when_text
    assert "checksum" in when_text.lower()


# --------------------------------------------------------------------------
# #16310 review round 6, BLOCKING (reachability): main.yml wiring for
# backend/frontend is provisioning-only. Prove the provisioning half of that
# claim rather than asserting it in a comment -- a playbook that stops
# running a role in full would silently strand this wiring exactly like the
# update path already did.
# --------------------------------------------------------------------------


def _play_applies_role_in_full(playbook_path, role_name: str) -> bool:
    plays = yaml.safe_load(playbook_path.read_text(encoding="utf-8"))
    for play in plays if isinstance(plays, list) else []:
        if not isinstance(play, dict):
            continue
        for entry in play.get("roles") or []:
            name = entry.get("role") or entry.get("name") if isinstance(entry, dict) else entry
            if name == role_name:
                return True
        for task in _flatten(play.get("tasks") or []):
            include = task.get("ansible.builtin.include_role") or task.get("include_role")
            if isinstance(include, dict) and include.get("name") == role_name and "tasks_from" not in include:
                return True
    return False


@pytest.mark.parametrize(
    "playbook_rel_path,role_name",
    [
        # #16310 review round 10: path relative to _ANSIBLE_ROOT, not
        # hardcoded under playbooks/ -- site.yml lives directly under
        # ansible/, not ansible/playbooks/ (its only
        # tracked location), and a wrong join made this parametrization
        # fail on "file not found" rather than the role check it exists to
        # run.
        ("playbooks/provision-fleet-roles.yml", "backend"),
        ("playbooks/provision-fleet-roles.yml", "frontend"),
        ("site.yml", "backend"),
        # deploy-slm-manager.yml (SLM manager provisioning) applies
        # roles/slm_manager in full via a bare `roles:` list entry
        # (`- role: slm_manager`, no tasks_from) -- the provisioning path for
        # roles/slm_manager/tasks/main.yml's own #16310 wiring. Nothing else
        # in CI would catch a future switch to `tasks_from`.
        ("playbooks/deploy-slm-manager.yml", "slm_manager"),
        # site.yml's frontend play references a role named "frontend_app",
        # which does not exist under roles/ -- a pre-existing, unrelated
        # defect (not introduced by #16310) filed separately rather than
        # fixed here. provision-fleet-roles.yml's Phase 4b (checked above)
        # is frontend's real, working provisioning path.
    ],
)
def test_provisioning_playbooks_run_the_role_in_full(playbook_rel_path, role_name) -> None:
    path = _ANSIBLE_ROOT / playbook_rel_path
    assert path.is_file(), f"{path} not found"
    assert _play_applies_role_in_full(path, role_name), (
        f"{playbook_rel_path}: no play applies roles/{role_name} in full (no `tasks_from`) -- "
        f"the main.yml #16310 wiring for {role_name} would be provisioning-unreachable too"
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="#16342: site.yml's frontend play references nonexistent role frontend_app",
)
def test_site_yml_frontend_play_applies_only_existing_roles() -> None:
    """The CORRECT end state (#16342), not "the bug exists" -- an assertion
    that the bug exists would redden this unrelated PR the moment #16342 is
    fixed. `xfail(strict=True)` instead: today this fails as expected
    (`frontend_app` does not exist), and once #16342 lands the assertion
    starts passing, which strict xfail reports as a FAILURE ("unexpected
    pass"), forcing the marker's removal -- the same pattern
    tests/test_update_all_applies_roles_12959.py's own docstring describes
    using for exactly this reason (a baseline would have quietly absorbed
    the fix and kept claiming the problem was still there, the #12894
    lesson).

    #16310 review round 10: `raises=AssertionError` plus a `pytest.fail`
    (not a plain `assert`) for the file-existence check below -- a strict
    xfail with no `raises=` treats ANY failure as the expected one, so a
    missing/moved site.yml (a `FileNotFoundError` from `read_text`, or an
    `AssertionError` from a plain `assert path.is_file()`) would ALSO read
    as "confirmed #16342", silently. `pytest.fail` raises `Failed`, not
    `AssertionError`, so it falls outside `raises=` and surfaces as a real,
    unmasked failure instead.
    """
    site_yml_path = _ANSIBLE_ROOT / "site.yml"
    if not site_yml_path.is_file():
        pytest.fail(f"{site_yml_path} not found", pytrace=False)
    site_yml = yaml.safe_load(site_yml_path.read_text(encoding="utf-8"))
    frontend_play = next((p for p in site_yml if isinstance(p, dict) and p.get("hosts") == "frontend"), None)
    assert frontend_play is not None, "site.yml: no play with hosts: frontend"
    role_names = [e.get("role") or e.get("name") if isinstance(e, dict) else e for e in frontend_play.get("roles", [])]
    missing = [name for name in role_names if not (_ANSIBLE_ROOT / "roles" / name).is_dir()]
    assert missing == [], f"site.yml Frontend play references nonexistent role(s): {missing}"


def test_slm_agent_role_is_imported_in_full_by_update_all_nodes() -> None:
    """#16310 review round 6: roles/slm_agent/tasks/main.yml's own
    sync_deletions wiring is reachable from update-all-nodes.yml ONLY if
    that playbook actually imports the role in full (no tasks_from)."""
    plays = yaml.safe_load((_ANSIBLE_ROOT / _UPDATE_ALL_PLAYBOOK).read_text(encoding="utf-8"))
    found = False
    for task in _flatten(plays):
        include = (
            task.get("ansible.builtin.import_role")
            or task.get("import_role")
            or task.get("ansible.builtin.include_role")
            or task.get("include_role")
        )
        if isinstance(include, dict) and include.get("name") == "slm_agent" and "tasks_from" not in include:
            found = True
            break
    assert found, f"{_UPDATE_ALL_PLAYBOOK}: no full (no tasks_from) import of the slm_agent role found"
