# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Stack-only CI policy for the dispatch watchdog (#23032)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import datetime, timedelta, timezone

import pytest
from repo_tests._paths import repo_root

_SCRIPTS = repo_root() / "pipeline-scripts"
NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
STACK_ONLY_WORKFLOW = "name: CI\non:\n  push:\n    branches: [main]\n  workflow_dispatch:\njobs: {}\n"
PR_WORKFLOW = "name: Gate\non:\n  pull_request:\n    branches: [main]\njobs: {}\n"
PR_LIST_WORKFLOW = "name: Gate\non: [push, pull_request_target]\njobs: {}\n"
PR_STRING_WORKFLOW = "name: Gate\non: pull_request\njobs: {}\n"
COMMENT_ONLY_WORKFLOW = "# pull_request is deliberately not a trigger\non:\n  push: {}  # not pull_request\njobs: {}\n"


def _load(name):
    sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def policy():
    return _load("ci_stack_policy")


@pytest.fixture(scope="module")
def wd():
    return _load("ci_dispatch_watchdog")


def _ts(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("text", [PR_WORKFLOW, PR_LIST_WORKFLOW, PR_STRING_WORKFLOW])
def test_a_pull_request_trigger_is_detected(policy, text):
    assert policy.declares_pr_trigger(text) is True


@pytest.mark.parametrize("text", [STACK_ONLY_WORKFLOW, COMMENT_ONLY_WORKFLOW])
def test_no_trigger_or_a_comment_only_mention_is_not_a_pull_request_trigger(policy, text):
    assert policy.declares_pr_trigger(text) is False


def test_unparseable_workflow_text_cannot_show_absence(policy):
    assert policy.declares_pr_trigger("on: [unclosed\n  - : :") is True


def test_a_missing_pyyaml_fails_closed(policy, monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    assert policy.declares_pr_trigger(STACK_ONLY_WORKFLOW) is True


def test_a_malformed_on_list_cannot_show_absence(policy):
    assert policy.declares_pr_trigger("on: [push, {pull_request: null}]\n") is True


def test_a_missing_or_null_on_cannot_show_absence(policy):
    assert policy.declares_pr_trigger("name: x\njobs: {}\n") is True
    assert policy.declares_pr_trigger("name: x\non:\njobs: {}\n") is True


def test_an_empty_workflow_dir_is_unknown(policy, tmp_path):
    assert policy.stack_only_policy(str(tmp_path)) is None


def test_stack_only_policy_reads_the_whole_directory(policy, tmp_path):
    (tmp_path / "a.yml").write_text(STACK_ONLY_WORKFLOW, encoding="utf-8")
    assert policy.stack_only_policy(str(tmp_path)) is True
    (tmp_path / "b.yaml").write_text(PR_WORKFLOW, encoding="utf-8")
    assert policy.stack_only_policy(str(tmp_path)) is False


def test_an_unreadable_workflow_dir_is_unknown(policy, tmp_path):
    assert policy.stack_only_policy(str(tmp_path / "missing")) is None


def test_no_runs_with_stack_only_is_policy_not_failure(wd):
    state, description = wd.classify_dispatch([], _ts(120), NOW, 10, 30, stack_only=True)
    assert state == "success"
    assert description == "no per-PR CI by policy — awaiting stack dispatch"


def test_no_runs_without_stack_only_is_still_a_failure(wd):
    state, description = wd.classify_dispatch([], _ts(120), NOW, 10, 30)
    assert state == "failure"
    assert "never dispatched" in description


def test_parked_runs_still_fail_under_stack_only(wd):
    run = {"id": 1, "name": "x", "status": "completed", "conclusion": "action_required", "created_at": _ts(60)}
    state, _ = wd.classify_dispatch([run], _ts(60), NOW, 10, 30, stack_only=True)
    assert state == "failure"


class _Api:
    repository = "o/r"

    def __init__(self):
        self.statuses = []

    def runs_for_sha(self, sha):
        return []

    def set_status(self, sha, state, context, description, target):
        self.statuses.append((state, description))
        return 201


def _publish(wd, workflow_dir):
    head = wd.PullHead(number=7, sha="d" * 40, updated_at=_ts(120), url="u", same_repo=True)
    config = {"grace_minutes": 10, "stall_minutes": 30, "status_context": "ctx", "workflow_dir": str(workflow_dir)}
    api = _Api()
    wd.publish_dispatch_states(api, [head], config, dry_run=False, pool_serving=True)
    return api.statuses[0][0]


def test_publish_reads_the_policy_from_the_workflow_dir(wd, tmp_path):
    (tmp_path / "ci.yml").write_text(STACK_ONLY_WORKFLOW, encoding="utf-8")
    assert _publish(wd, tmp_path) == "success"
    (tmp_path / "gate.yml").write_text(PR_WORKFLOW, encoding="utf-8")
    assert _publish(wd, tmp_path) == "failure"


def test_an_unreadable_workflow_dir_keeps_the_failure(wd, tmp_path):
    assert _publish(wd, tmp_path / "missing") == "failure"
