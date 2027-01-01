# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21873: the update tells the SLM the new commit, at the SLM's address, signed in, and reports a failure."""

import yaml
from repo_tests._ansible_tasks import eval_when, named, when_of
from repo_tests._paths import repo_root

_PLAYBOOK = repo_root() / "autobot-slm-backend" / "ansible" / "playbooks" / "update-all-nodes.yml"


def _block() -> dict:
    plays = yaml.safe_load(_PLAYBOOK.read_text(encoding="utf-8"))
    return named([t for play in plays for t in play.get("tasks", [])], "Tell the SLM about the new commit")


def _notify() -> dict:
    return named(_block()["block"], "Notify SLM of new commit")


def test_it_goes_to_the_slm_with_the_playbooks_token() -> None:
    names = [t["name"] for t in _block()["block"]]
    assert "Authenticate to the SLM" in names[0]
    assert _notify()["uri"]["url"] == "https://{{ slm_host }}/slm/api/code-source/notify"
    assert _notify()["uri"]["headers"]["Authorization"] == "Bearer {{ slm_api_token }}"
    assert _notify()["no_log"] is True


def test_only_200_counts_and_anything_else_is_reported() -> None:
    assert _notify()["uri"]["status_code"] == [200]
    report = when_of(named(_block()["block"], "did not arrive"))
    assert not eval_when(report, slm_api_token="t", slm_commit_notify={"status": 200})
    for answer in ({"status": 404}, {"status": 403}, {"status": -1}, {}):
        assert eval_when(report, slm_api_token="t", slm_commit_notify=answer), answer
    assert eval_when(report, slm_api_token="", slm_commit_notify={})


def test_a_rollback_is_still_not_announced() -> None:
    assert "not deploy_is_rollback | bool" in _block()["when"]
