# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Update All refreshes our Grafana dashboards on a host that has them (#24628)."""

from __future__ import annotations

import jinja2
import yaml
from repo_tests._ansible_tasks import includes_tasks_file, load_tasks, named
from repo_tests._paths import repo_root

_ROOT = repo_root()
_ANSIBLE = _ROOT / "autobot-slm-backend/ansible"
_TASKS = _ANSIBLE / "roles/monitoring/tasks/grafana_dashboards.yml"
_SOURCE = "autobot-infrastructure/shared/config/grafana/dashboards"


def _refresh() -> list[dict]:
    return named(load_tasks(_TASKS), "Refresh or install our dashboards")["block"]


def _grafana_play() -> dict:
    plays = yaml.safe_load((_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8"))
    (play,) = [p for p in plays if str(p.get("name", "")).startswith("Play 2d ")]
    return play


def _sets_the_report(tasks: list[dict]) -> bool:
    """Whether one of *tasks* assigns the line the summary shows, not merely mentions its name."""
    return any("grafana_dashboards_report" in (task.get("ansible.builtin.set_fact") or {}) for task in tasks)


def test_play_2d_ends_with_the_refresh_which_never_creates_and_is_rescued() -> None:
    last = _grafana_play()["tasks"][-1]
    assert includes_tasks_file([last], "grafana_dashboards")
    include, report = last["block"]
    assert include["vars"] == {"grafana_dashboards_create": False}
    assert include["ansible.builtin.include_role"]["apply"]["become"] is True
    assert _sets_the_report([report]) and _sets_the_report(last["rescue"])


def test_only_an_assignment_counts_as_recording_the_report() -> None:
    assert _sets_the_report([{"ansible.builtin.set_fact": {"grafana_dashboards_report": "a: not refreshed"}}])
    assert not _sets_the_report([{"ansible.builtin.debug": {"msg": "grafana_dashboards_report not recorded"}}])
    assert not _sets_the_report([{"ansible.builtin.set_fact": {"other": "grafana_dashboards_report"}}])


def test_the_switch_of_the_role_keeps_the_updater_from_writing_dashboards() -> None:
    last = _grafana_play()["tasks"][-1]
    assert last["vars"] == {"dashboards_wanted": "{{ grafana_deploy_dashboards | default(true) | bool }}"}
    assert last["block"][0]["when"] == "dashboards_wanted | bool"


def test_the_summary_says_when_a_host_was_not_looked_at() -> None:
    text = (_ANSIBLE / "playbooks/update-all-nodes.yml").read_text(encoding="utf-8")
    (line,) = [line for line in text.splitlines() if '- "  Grafana dashboards: ' in line]
    template = jinja2.Environment().from_string(yaml.safe_load(line)[0])
    groups = {"slm_server": ["a"], "monitoring_vm": ["a", "b"]}
    shown = template.render(groups=groups, hostvars={"a": {"grafana_dashboards_report": "a: 1 written"}, "b": {}})
    assert shown.strip() == "Grafana dashboards: a: 1 written | b: not looked at"
    assert template.render(groups={}, hostvars={}).strip() == "Grafana dashboards: not looked at"


def test_only_a_host_with_our_dashboards_is_touched_unless_creating() -> None:
    present = named(load_tasks(_TASKS), "Look for our dashboards on this host")["ansible.builtin.find"]
    assert present == {"paths": "/var/lib/grafana/dashboards", "patterns": "autobot-*.json"}
    gate = named(load_tasks(_TASKS), "Refresh or install our dashboards")["when"]
    assert gate == "grafana_dashboards_create | default(true) | bool or _grafana_dashboards_present.matched > 0"


def test_each_replaced_file_is_kept_and_nothing_is_removed() -> None:
    replace = named(_refresh(), "Replace what differs and report it")
    copy = named(replace["block"], "Copy our dashboards")["ansible.builtin.copy"]
    assert (copy["backup"], copy["owner"], copy["group"], copy["mode"]) == (True, "root", "grafana", "0640")
    assert "state: absent" not in _TASKS.read_text(encoding="utf-8")
    # `always`: a copy that fails comes after files that were replaced.
    assert "backup_file" in str(named(replace["always"], "Name the replaced dashboards"))


def test_the_source_is_looked_up_and_holds_our_dashboards() -> None:
    """``first_found`` fails where neither tree has the file, so an empty source is never a success."""
    find = str(named(_refresh(), "Find our dashboards in the repo"))
    assert _SOURCE in find and "first_found" in find and "errors=" not in find and "skip" not in find
    assert (_ROOT / _SOURCE / "autobot-system.json").is_file()
    assert len(list((_ROOT / _SOURCE).glob("autobot-*.json"))) >= 10
