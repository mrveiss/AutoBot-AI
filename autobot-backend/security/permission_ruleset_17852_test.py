# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One base ruleset in every install, deny and ask active, allow not (#17852)."""

import shutil
from pathlib import Path

import pytest
import yaml

from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionAction, PermissionConfig, PermissionMode
from security.permission_ruleset import SOURCE_RULESET, base_ruleset_path
from services.permission_matcher import MatchResult, PermissionMatcher

DENY, ASK, PENDING_ALLOW = 31, 46, 50
_ANSIBLE = "autobot-slm-backend/ansible"
_COPY_TASKS = f"{_ANSIBLE}/roles/backend/tasks/permission_rules.yml"


def _matcher(path: Path, mode: PermissionMode = PermissionMode.DEFAULT, is_admin: bool = False) -> PermissionMatcher:
    return PermissionMatcher(rules_file=str(path), mode=mode, is_admin=is_admin)


@pytest.fixture
def base() -> PermissionMatcher:
    return _matcher(project_root() / SOURCE_RULESET, is_admin=True)


def _yaml(relative: str):
    return yaml.safe_load((project_root() / relative).read_text(encoding="utf-8"))


# -- what loads, and where from ------------------------------------------------


@pytest.mark.parametrize(
    "placed",
    [str(SOURCE_RULESET), "config/permission_rules.yaml", "autobot-backend/config/permission_rules.yaml"],
    ids=["checkout", "ansible", "image"],
)
def test_each_layout_loads_the_deny_and_ask_rules_and_no_allow(tmp_path: Path, placed: str) -> None:
    target = tmp_path / placed
    target.parent.mkdir(parents=True)
    shutil.copy(project_root() / SOURCE_RULESET, target)

    found = base_ruleset_path(tmp_path / "autobot-backend")
    matcher = _matcher(found)

    assert found == target
    assert (len(matcher.deny_rules), len(matcher.ask_rules), len(matcher.allow_rules)) == (DENY, ASK, 0)
    assert matcher.unavailable_reason is None


def test_the_default_matcher_reads_the_base_ruleset() -> None:
    assert PermissionConfig.model_fields["rules_file"].default == ""
    assert base_ruleset_path() == project_root() / SOURCE_RULESET


def test_the_allow_rules_are_kept_for_review() -> None:
    data = _yaml(str(SOURCE_RULESET))

    assert len(data["allow_rules_pending_review"]) == PENDING_ALLOW
    assert "allow" not in data["default_rules"]


def test_the_image_and_ansible_copy_the_base_ruleset_to_a_place_that_is_read() -> None:
    dockerfile = (project_root() / "docker/backend/Dockerfile").read_text(encoding="utf-8")
    copy = _yaml(_COPY_TASKS)[1]["ansible.builtin.copy"]

    assert f"COPY {SOURCE_RULESET} /app/autobot-backend/config/permission_rules.yaml" in dockerfile
    assert copy["src"] == f"{{{{ code_source_dir }}}}/{SOURCE_RULESET}"
    assert copy["dest"] == "{{ backend_install_dir | dirname }}/config/permission_rules.yaml"


def test_provisioning_and_the_builtin_update_both_apply_the_copy() -> None:
    main = (project_root() / _ANSIBLE / "roles/backend/tasks/main.yml").read_text(encoding="utf-8")
    plays = _yaml(f"{_ANSIBLE}/playbooks/update-all-nodes.yml")
    included = [
        task["ansible.builtin.include_role"].get("tasks_from")
        for play in plays
        for task in play.get("tasks", [])
        if "ansible.builtin.include_role" in task
    ]

    assert "file: permission_rules.yml" in main
    assert "permission_rules" in included


@pytest.mark.parametrize("reviewed", [None, False, "yes"])
def test_an_allow_rule_not_marked_reviewed_is_not_loaded(tmp_path: Path, reviewed) -> None:
    allow = {"pattern": "ls *"} if reviewed is None else {"pattern": "ls *", "reviewed": reviewed}
    path = tmp_path / "rules.yaml"
    path.write_text(yaml.safe_dump({"default_rules": {"allow": [allow], "deny": []}}), encoding="utf-8")

    assert _matcher(path).allow_rules == []


# -- a base deny wins ----------------------------------------------------------


@pytest.mark.parametrize("pattern", ["reboot", "*", "re*"])
def test_no_allow_rule_overrides_a_base_deny(base: PermissionMatcher, pattern: str) -> None:
    assert base.add_rule("Bash", pattern, PermissionAction.ALLOW)

    assert base.match("Bash", "reboot")[0] == MatchResult.DENY


def test_dont_ask_mode_keeps_the_base_deny(base: PermissionMatcher) -> None:
    assert base.set_mode(PermissionMode.DONT_ASK)

    assert base.match("Bash", "ls; reboot")[0] == MatchResult.DENY


def test_a_base_deny_cannot_be_removed_but_an_added_one_can(base: PermissionMatcher) -> None:
    assert base.remove_rule("Bash", "reboot") is False
    assert base.match("Bash", "reboot")[0] == MatchResult.DENY

    base.add_rule("Bash", "reboot", PermissionAction.DENY)
    base.add_rule("Bash", "true", PermissionAction.DENY)

    assert base.remove_rule("Bash", "true") is True
    assert base.match("Bash", "true")[0] == MatchResult.DEFAULT
    assert base.remove_rule("Bash", "reboot") is True
    assert base.match("Bash", "reboot")[0] == MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    [
        "a; rm -rf /",
        "true && rm  -rf \t /",
        "  reboot  ",
        "ls\nreboot",
        "false || halt",
        "echo x | sudo  su",
        "(poweroff)",
        "sleep 1 & reboot",
    ],
)
def test_spacing_and_chaining_do_not_avoid_a_deny(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.DENY


@pytest.mark.parametrize("command", ["echo 'a; reboot'", "ls -la", "echo reboot"])
def test_contrast_a_command_that_runs_nothing_denied(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.DEFAULT


def test_an_ask_rule_reaches_a_chained_command(base: PermissionMatcher) -> None:
    assert base.match("Bash", "cd x && curl  http://example.invalid")[0] == MatchResult.ASK


def test_an_allow_rule_does_not_carry_a_second_command(base: PermissionMatcher) -> None:
    base.add_rule("Bash", "ls *", PermissionAction.ALLOW)

    assert base.match("Bash", "ls -la")[0] == MatchResult.ALLOW
    assert base.match("Bash", "ls -la; whoami")[0] == MatchResult.DEFAULT


# -- no ruleset is not "no rules" ---------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "{}",
        "default_rules: []",
        "default_rules: {ask: []}",
        "{{{",
        "default_rules: {deny: [{tool: Bash}]}",
        "default_rules: {deny: [], ask: curl}",
    ],
)
def test_an_unusable_ruleset_asks_for_everything_in_every_mode(tmp_path: Path, body) -> None:
    path = tmp_path / "rules.yaml"
    if body is not None:
        path.write_text(body, encoding="utf-8")

    for mode in PermissionMode:
        matcher = _matcher(path, mode=mode, is_admin=True)
        result, rule = matcher.match("Bash", "ls")

        assert result == MatchResult.ASK, mode
        assert rule.description.startswith("Permission rules unavailable"), mode


def test_contrast_an_explicitly_empty_ruleset_means_no_rules(tmp_path: Path) -> None:
    path = tmp_path / "rules.yaml"
    path.write_text("default_rules: {deny: []}", encoding="utf-8")
    matcher = _matcher(path)

    assert matcher.unavailable_reason is None
    assert matcher.match("Bash", "ls")[0] == MatchResult.DEFAULT
