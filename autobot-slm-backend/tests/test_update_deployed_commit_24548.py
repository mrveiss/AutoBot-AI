# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24548: one commit, the one the archives are built from, is what an update names everywhere."""

import yaml
from repo_tests._ansible_tasks import eval_when, named
from repo_tests._paths import repo_root

_PLAYBOOKS = repo_root() / "autobot-slm-backend" / "ansible" / "playbooks"
_DEPLOYED = "hostvars['localhost']['deploy_commit_full'].stdout"


def _tasks(playbook: str) -> list[dict]:
    plays = yaml.safe_load((_PLAYBOOKS / playbook).read_text(encoding="utf-8"))
    return [t for play in plays for t in play.get("tasks", [])]


def _mark_synced(playbook: str) -> list[dict]:
    return [t for t in _tasks(playbook) if "mark-synced" in str((t.get("uri") or {}).get("url", ""))]


def test_the_commit_is_resolved_from_deploy_ref_before_the_archives_are_built_from_it() -> None:
    names = [t["name"] for t in _tasks("update-all-nodes.yml")]
    resolve = named(_tasks("update-all-nodes.yml"), "Get full commit hash")
    assert resolve["command"].strip().endswith("{{ deploy_ref }}")
    for archive in ("Create component archives", "Create AI Stack archive"):
        task = named(_tasks("update-all-nodes.yml"), archive)
        assert "archive {{ deploy_commit_full.stdout }}" in task["shell"]
        assert names.index(resolve["name"]) < names.index(task["name"])


def test_the_marker_the_notification_and_mark_synced_name_that_commit() -> None:
    tasks = _tasks("update-all-nodes.yml")
    assert _DEPLOYED in named(tasks, "Record deployed commit marker")["vars"]["deployed_commit_value"]
    assert _DEPLOYED in named(tasks, "Notify SLM of the deployed commit")["uri"]["body"]["commit"]
    marks = _mark_synced("update-all-nodes.yml")
    assert len(marks) == 2
    for task in marks:
        assert task["uri"]["body"] == "{{ {'version': " + _DEPLOYED + "} }}", task["name"]


def test_a_single_node_update_names_the_commit_its_marker_records() -> None:
    (mark,) = _mark_synced("update-node.yml")
    assert "slm_cache_commit" in mark["uri"]["body"]
    assert "when" not in named(_tasks("update-node.yml"), "Resolve the commit the SLM cache was built from")


def test_only_an_slm_deployment_stops_on_an_unreadable_checkout() -> None:
    failed = named(_tasks("update-node.yml"), "Resolve the commit the SLM cache was built from")["failed_when"]
    slm, other = ["autobot-slm-backend"], ["autobot-backend"]
    assert eval_when(failed, slm_cache_commit={"rc": 128}, resolved_role_names=slm)
    assert not eval_when(failed, slm_cache_commit={"rc": 128}, resolved_role_names=other)
    assert not eval_when(failed, slm_cache_commit={"rc": 0}, resolved_role_names=slm)
