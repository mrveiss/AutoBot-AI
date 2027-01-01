# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#21873: the SLM is told the commit it now runs: after its deployment, signed in, and a failure is reported."""

import jinja2
import pytest
import yaml
from repo_tests._ansible_tasks import eval_when, named, when_of
from repo_tests._paths import repo_root

_PLAYBOOK = repo_root() / "autobot-slm-backend" / "ansible" / "playbooks" / "update-all-nodes.yml"
_NOTIFY = "Notify SLM of the deployed commit"


def _plays() -> list[dict]:
    return yaml.safe_load(_PLAYBOOK.read_text(encoding="utf-8"))


def _play(prefix: str) -> list[dict]:
    return next(p for p in _plays() if p.get("name", "").startswith(prefix))["tasks"]


def _task(fragment: str) -> dict:
    return named(_play("Play 1 "), fragment)


def _announces(**state: object) -> bool:
    """Whether a run in *state* announces a commit, by the play's own expression."""
    decide = _task("Decide whether this run announces")
    expression = decide["set_fact"]["slm_commit_announced"]
    env = jinja2.Environment(autoescape=False)  # noqa: S701 - a condition, not markup
    env.filters["bool"] = lambda value: str(value).lower() in {"true", "yes", "1"}
    base = {"inventory_hostname": "slm", "slm_manager_node_id": "slm"}
    return env.from_string(expression).render(**(base | decide["vars"] | state)).strip() == "True"


def _tags(tasks: list[dict]) -> set[str]:
    """Every tag of *tasks*, those inside blocks too."""
    found: set[str] = set()
    for task in tasks:
        tags = task.get("tags", [])
        found |= {tags} if isinstance(tags, str) else set(tags)
        for part in ("block", "rescue", "always"):
            found |= _tags(task.get(part, []))
    return found


def test_every_tag_of_the_slms_play_stops_the_announcement_except_the_agents() -> None:
    for tag in _tags(_play("Play 1 ")) - {"always", "slm-agent"}:
        assert not _announces(ansible_skip_tags=[tag]), tag
    assert _announces(ansible_skip_tags=["slm-agent"])
    assert _announces(ansible_skip_tags=["another-plays-tag"])


def test_it_is_sent_once_and_only_after_the_slm_is_deployed_restarted_and_healthy() -> None:
    every = [t for play in _plays() for t in play.get("tasks", [])]
    assert sum("code-source/notify" in str(t.get("uri", "")) for t in every) == 1
    names = [t["name"] for t in _play("Play 1 ")]
    at = next(i for i, name in enumerate(names) if _NOTIFY in name)
    for earlier in ("Deploy autobot-slm-backend", "Restart backend service", "Wait for API to be ready"):
        assert next(i for i, name in enumerate(names) if earlier in name) < at, earlier
    assert at < next(i for i, name in enumerate(names) if "Mark node as synced" in name)


@pytest.mark.parametrize(
    "state",
    (
        {"inventory_hostname": "another-node"},
        {"deploy_is_rollback": True},
        {"ansible_run_tags": ["backend"]},
        {"ansible_skip_tags": ["slm"]},
        {"ansible_skip_tags": ["slm-backend"]},
        {"ansible_skip_tags": ["restart"]},
        {"ansible_skip_tags": ["shared"]},
        {"ansible_skip_tags": ["deps"]},
        {"ansible_skip_tags": ["migrate"]},
        {"ansible_skip_tags": ["systemd"]},
    ),
)
def test_a_run_that_does_not_deploy_and_restart_the_slm_announces_nothing(state) -> None:
    assert _announces()
    assert not _announces(**state)
    assert "slm_commit_announced | bool" in _task(_NOTIFY)["when"]


def test_it_goes_to_the_slm_with_the_playbooks_token_and_does_not_stop_the_run() -> None:
    notify = _task(_NOTIFY)
    assert notify["uri"]["url"] == "https://{{ slm_host }}/slm/api/code-source/notify"
    assert notify["uri"]["headers"]["Authorization"] == "Bearer {{ slm_api_token }}"
    assert notify["uri"]["status_code"] == [200]
    assert notify["ignore_errors"] is True
    assert notify["no_log"] is True


def test_the_playbooks_token_is_obtained_before_the_notification() -> None:
    names = [t["name"] for t in _play("Play 1 ")]
    auth = _task("Authenticate to the SLM")
    assert auth["tags"] == ["always"]
    assert auth["ansible.builtin.import_tasks"].endswith("slm_api_auth.yml")
    assert names.index(auth["name"]) < names.index(_task(_NOTIFY)["name"])


def test_it_names_the_commit_resolved_from_deploy_ref() -> None:
    assert _task(_NOTIFY)["uri"]["body"]["commit"] == "{{ hostvars['localhost']['deploy_commit_full'].stdout }}"
    (resolve,) = [t for play in _plays() for t in play.get("tasks", []) if t.get("register") == "deploy_commit_full"]
    assert resolve["command"].strip().endswith("{{ deploy_ref }}")


def test_it_is_sent_from_the_controller_without_privilege() -> None:
    notify = _task(_NOTIFY)
    assert notify["delegate_to"] == "localhost"
    assert notify["become"] is False


def test_anything_but_200_is_reported() -> None:
    report = when_of(_task("commit notification that did not arrive"))
    assert not eval_when(report, slm_commit_announced=True, slm_commit_notify={"status": 200})
    for answer in ({"status": 404}, {"status": 403}, {"status": -1}, {}):
        assert eval_when(report, slm_commit_announced=True, slm_commit_notify=answer), answer
    assert not eval_when(report, slm_commit_announced=False, slm_commit_notify={})
