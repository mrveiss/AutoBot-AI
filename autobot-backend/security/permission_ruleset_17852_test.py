# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One base ruleset in every install, deny and ask active, allow not (#17852)."""

import asyncio
import itertools
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from api.permissions import get_permission_status
from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionAction, PermissionConfig, PermissionMode, config
from autobot_shared.status_enums import CommandRisk
from secure_command_executor import SecureCommandExecutor
from security.permission_ruleset import SOURCE_RULESET, base_ruleset_path
from security_layer import SecurityLayer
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


_REAL = SOURCE_RULESET.as_posix()
_IMAGE = "autobot-backend/config/permission_rules.yaml"
_ANSIBLE_COPY = "config/permission_rules.yaml"
_CODE_SOURCE = f"code_source/{_REAL}"
_STUB = "# old install\n{}\n"
_OTHER = "default_rules: {deny: [{pattern: other}]}"


def _tree(tmp_path: Path, monkeypatch, files: dict) -> Path:
    """A deployed tree (or a checkout, when ``.git`` is among the files) holding *files*."""
    monkeypatch.setenv("AUTOBOT_CODE_SOURCE", str(tmp_path / "code_source"))
    (tmp_path / "autobot_shared").mkdir()
    for relative, body in files.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return base_ruleset_path(tmp_path)


@pytest.mark.parametrize(
    "files, chosen",
    [
        pytest.param({".git": "", _REAL: "real", _ANSIBLE_COPY: _OTHER}, _REAL, id="checkout"),
        pytest.param({_IMAGE: "real", _ANSIBLE_COPY: _OTHER, _REAL: _OTHER}, _IMAGE, id="image-over-volume"),
        pytest.param({_ANSIBLE_COPY: "real", _CODE_SOURCE: _OTHER, _REAL: _OTHER}, _ANSIBLE_COPY, id="ansible"),
        pytest.param({_IMAGE: _STUB, _ANSIBLE_COPY: "real"}, _ANSIBLE_COPY, id="synced-stub-passed-over"),
        pytest.param({_ANSIBLE_COPY: _STUB, _CODE_SOURCE: "real", _REAL: _OTHER}, _CODE_SOURCE, id="old-host-stub"),
        pytest.param({_CODE_SOURCE: "real", _REAL: _OTHER}, _CODE_SOURCE, id="install-sh-stale-copy"),
        pytest.param({_REAL: "real"}, _REAL, id="no-code-source"),
        pytest.param({_ANSIBLE_COPY: "{{{", _CODE_SOURCE: _OTHER}, _ANSIBLE_COPY, id="broken-is-not-replaced"),
        pytest.param({_ANSIBLE_COPY: _STUB}, _ANSIBLE_COPY, id="only-a-stub"),
    ],
)
def test_the_ruleset_that_wins_among_several(tmp_path: Path, monkeypatch, files: dict, chosen: str) -> None:
    real = (project_root() / SOURCE_RULESET).read_text(encoding="utf-8")
    files = {name: real if body == "real" else body for name, body in files.items()}

    assert _tree(tmp_path, monkeypatch, files) == tmp_path / chosen


@pytest.mark.parametrize("placed", [_IMAGE, _ANSIBLE_COPY, _CODE_SOURCE], ids=["image", "ansible", "install"])
def test_each_layout_loads_the_deny_and_ask_rules_and_no_allow(tmp_path: Path, monkeypatch, placed: str) -> None:
    real = (project_root() / SOURCE_RULESET).read_text(encoding="utf-8")

    matcher = _matcher(_tree(tmp_path, monkeypatch, {placed: real}))

    assert (len(matcher.deny_rules), len(matcher.ask_rules), len(matcher.allow_rules)) == (DENY, ASK, 0)
    assert matcher.unavailable_reason is None


def test_an_old_host_with_only_the_stub_asks_for_everything(tmp_path: Path, monkeypatch) -> None:
    matcher = _matcher(_tree(tmp_path, monkeypatch, {_ANSIBLE_COPY: _STUB}))

    assert matcher.match("Bash", "ls")[0] == MatchResult.ASK


def test_the_default_matcher_reads_the_base_ruleset() -> None:
    assert PermissionConfig.model_fields["rules_file"].default == ""
    assert base_ruleset_path() == project_root() / SOURCE_RULESET

    with patch.object(config.permission, "rules_file", ""):
        matcher = PermissionMatcher()

    assert (len(matcher.deny_rules), len(matcher.ask_rules)) == (DENY, ASK)
    assert matcher.unavailable_reason is None
    assert matcher.match("Bash", "reboot")[0] == MatchResult.DENY


def _with_override(tmp_path: Path, body: str) -> PermissionMatcher:
    """The default matcher with ``AUTOBOT_PERMISSION_RULES_FILE`` naming a file holding *body*."""
    path = tmp_path / "extra.yaml"
    path.write_text(body, encoding="utf-8")
    with patch.object(config.permission, "rules_file", str(path)):
        return PermissionMatcher(mode=PermissionMode.DEFAULT, is_admin=True)


def test_a_configured_file_adds_rules_and_takes_no_base_rule_away(tmp_path: Path) -> None:
    body = "default_rules: {deny: [], ask: [{pattern: 'extra-ask'}], allow: [{pattern: 'reboot', reviewed: true}]}"

    matcher = _with_override(tmp_path, body)

    assert (len(matcher.deny_rules), len(matcher.ask_rules)) == (DENY, ASK + 1)
    assert matcher.match("Bash", "reboot")[0] == MatchResult.DENY
    assert matcher.match("Bash", "extra-ask")[0] == MatchResult.ASK
    assert matcher.remove_rule("Bash", "reboot") is True  # the configured allow: the only one it may remove
    assert matcher.remove_rule("Bash", "reboot") is False
    assert matcher.match("Bash", "reboot")[0] == MatchResult.DENY


def test_a_configured_deny_is_added_and_can_be_removed(tmp_path: Path) -> None:
    matcher = _with_override(tmp_path, "default_rules: {deny: [{pattern: extra-deny}]}")

    assert matcher.match("Bash", "extra-deny")[0] == MatchResult.DENY
    assert matcher.remove_rule("Bash", "extra-deny") is True


def test_a_configured_file_that_is_the_old_stub_is_passed_over(tmp_path: Path) -> None:
    matcher = _with_override(tmp_path, _STUB)

    assert matcher.unavailable_reason is None
    assert (len(matcher.deny_rules), len(matcher.ask_rules)) == (DENY, ASK)


@pytest.mark.parametrize("body", ["", "[]", "{{{", "other: {}", "default_rules: {}"])
def test_an_unusable_configured_file_asks_and_keeps_the_base_deny(tmp_path: Path, body: str) -> None:
    matcher = _with_override(tmp_path, body)

    assert matcher.match("Bash", "ls")[0] == MatchResult.ASK
    assert matcher.match("Bash", "reboot")[0] == MatchResult.DENY


@pytest.mark.parametrize(
    "body, kind",
    [("{{{", "ParserError"), ("other: {}", "no_deny_list"), ("default_rules: {deny: [1]}", "malformed_rule")],
)
def test_an_unusable_configured_file_is_named_by_its_kind(tmp_path: Path, body: str, kind: str) -> None:
    assert _with_override(tmp_path, body).extra_rules_error == kind


def test_a_readable_configured_file_reports_no_error(tmp_path: Path) -> None:
    assert _with_override(tmp_path, "default_rules: {deny: []}").extra_rules_error is None


@pytest.mark.asyncio
async def test_the_status_route_says_the_configured_file_could_not_be_read(tmp_path: Path) -> None:
    matcher = _with_override(tmp_path, "secret-looking: [")
    with patch("api.permissions._admin_matcher", return_value=matcher):
        status = await get_permission_status(admin_check=True)

    assert status.extra_rules_error == matcher.extra_rules_error is not None
    assert "secret-looking" not in status.model_dump_json()


def test_the_allow_rules_are_kept_for_review() -> None:
    data = _yaml(str(SOURCE_RULESET))

    assert len(data["allow_rules_pending_review"]) == PENDING_ALLOW
    assert "allow" not in data["default_rules"]


def test_the_update_copy_is_tagged_and_leaves_the_restart_to_the_play() -> None:
    plays = _yaml(f"{_ANSIBLE}/playbooks/update-all-nodes.yml")
    (task,) = [
        task
        for play in plays
        for task in play.get("tasks", [])
        if task.get("ansible.builtin.include_role", {}).get("tasks_from") == "permission_rules"
    ]
    notify = _yaml(_COPY_TASKS)[1]["notify"]

    assert task["ansible.builtin.include_role"]["apply"] == {"tags": ["backend"]}
    assert task["vars"] == {"backend_permission_rules_notify_restart": False}
    assert "backend_permission_rules_notify_restart" in notify


def test_the_delivered_ruleset_is_owned_by_root_and_readable_by_the_service() -> None:
    copy = _yaml(_COPY_TASKS)[1]["ansible.builtin.copy"]

    assert (copy["owner"], copy["group"], copy["mode"]) == ("root", "{{ backend_group }}", "0640")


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
    assert base.match("Bash", "true")[0] == MatchResult.NO_RULE_MATCHED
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
    assert base.match("Bash", command)[0] == MatchResult.NO_RULE_MATCHED


def test_an_ask_rule_reaches_a_chained_command(base: PermissionMatcher) -> None:
    assert base.match("Bash", "cd x && curl  http://example.invalid")[0] == MatchResult.ASK


def test_an_allow_rule_does_not_carry_a_second_command(base: PermissionMatcher) -> None:
    base.add_rule("Bash", "ls *", PermissionAction.ALLOW)

    assert base.match("Bash", "ls -la")[0] == MatchResult.ALLOW
    assert base.match("Bash", "ls -la; whoami")[0] == MatchResult.NO_RULE_MATCHED


@pytest.mark.parametrize(
    "command",
    ["ls $(whoami)", 'ls "$(whoami)"', "ls `whoami`", "ls <(whoami)", "ls -la > listing.txt", "ls -la >> listing.txt"],
)
def test_an_allow_rule_covers_no_command_inside_and_no_written_file(base: PermissionMatcher, command: str) -> None:
    base.add_rule("Bash", "ls *", PermissionAction.ALLOW)

    assert base.match("Bash", command)[0] == MatchResult.NO_RULE_MATCHED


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
        "default_rules: {deny: [], at: 2026-13-45}",
        "[" * 20000,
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
    assert matcher.match("Bash", "ls")[0] == MatchResult.NO_RULE_MATCHED


# -- an ask is for a person ------------------------------------------------


@pytest.mark.parametrize("asked, approved", [(True, None), (False, True)])
def test_auto_approve_moderate_does_not_answer_an_ask_rule(asked: bool, approved) -> None:
    layer = SimpleNamespace(security_config={"auto_approve_moderate": True}, audit_log=lambda **_: None)
    data = {"risk": CommandRisk.MODERATE.value, "permission_ask": asked}

    assert SecurityLayer._check_auto_approve_moderate(layer, "cmd", data) is approved


@pytest.mark.asyncio
async def test_two_approval_requests_in_the_same_second_are_answered_separately() -> None:
    layer = SecurityLayer.__new__(SecurityLayer)
    layer.pending_approvals, layer.approval_results, layer.security_config = {}, {}, {}
    layer._approval_serial, layer.audit_log = itertools.count(), lambda **_: None
    data = {"command": "true", "risk": CommandRisk.HIGH.value, "reasons": [], "timestamp": 7.0}

    waiting = [asyncio.create_task(layer._command_approval_callback(dict(data))) for _ in range(2)]
    await asyncio.sleep(0)
    ids = [pending["command_id"] for pending in layer.get_pending_approvals()]
    for command_id in ids:
        layer.approve_command(command_id, True)

    assert len(set(ids)) == 2
    assert await asyncio.wait_for(asyncio.gather(*waiting), timeout=5) == [True, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("action, asked", [("ask", True), (None, False)])
async def test_the_approval_request_says_when_an_ask_rule_matched(action, asked: bool) -> None:
    callback = AsyncMock(return_value=True)
    executor = SecureCommandExecutor(require_approval_callback=callback, use_docker_sandbox=False)

    await executor._handle_approval_flow("true", CommandRisk.MODERATE, [], {}, False, action)

    assert callback.await_args.args[0]["permission_ask"] is asked


def test_a_base_ask_rule_cannot_be_removed_but_an_added_one_can(base: PermissionMatcher) -> None:
    assert base.remove_rule("Bash", "curl *") is False
    assert base.match("Bash", "curl x")[0] == MatchResult.ASK

    base.add_rule("Bash", "extra *", PermissionAction.ASK)

    assert base.remove_rule("Bash", "extra *") is True
    assert base.match("Bash", "extra x")[0] == MatchResult.NO_RULE_MATCHED


@pytest.mark.asyncio
@pytest.mark.parametrize("command, runs", [("reboot", 0), ("sudo reboot", 0), ("curl https://example.invalid/x", 1)])
async def test_bypass_skips_the_questions_not_the_refusals(command: str, runs: int) -> None:
    """``curl`` has an ask rule: the contrast, which runs without a question in bypass."""
    asked = AsyncMock(return_value=False)
    executor = SecureCommandExecutor(require_approval_callback=asked, use_docker_sandbox=False, is_admin=True)
    ran = AsyncMock(return_value={"return_code": 0})
    with (
        patch.object(config.permission, "enabled", True),
        patch.object(config.permission, "mode", PermissionMode.BYPASS),
    ):
        with patch.object(executor, "_execute_command", ran):
            await executor.run_shell_command(command)

    assert ran.await_count == runs
    assert asked.await_count == 0


@pytest.mark.parametrize("mode", [PermissionMode.BYPASS, PermissionMode.DONT_ASK])
def test_an_admin_mode_still_asks_about_a_line_that_cannot_be_read(mode: PermissionMode) -> None:
    matcher = _matcher(project_root() / SOURCE_RULESET, mode=mode, is_admin=True)

    assert matcher.match("Bash", "echo 'open")[0] == MatchResult.ASK
    assert matcher.match("Bash", "ls -la")[0] == MatchResult.ALLOW
