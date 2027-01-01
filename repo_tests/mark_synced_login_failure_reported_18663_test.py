# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The mark-synced tasks survive an authentication answer that has no ``status`` (#18663).

What is known: on a failed install run the login task reported ok while its registered result
had no ``status`` key, and a bare ``.status`` read then raised an opaque conditional error.
The cause is NOT established (candidates: privilege escalation, the discovered interpreter, a
request error that returns no status). Every read must tolerate the missing key, the
localhost-delegated tasks must not escalate, and the run must name the cause on the next
failure by reporting the non-secret shape of the result.

Since #20248 the request lives in the one shared task file that every playbook imports.
"""

from __future__ import annotations

import re

import yaml
from repo_tests._paths import repo_root

_PLAYBOOK = "autobot-slm-backend/ansible/playbooks/provision-fleet-roles.yml"
_AUTH = "autobot-slm-backend/ansible/_shared/tasks/slm_api_auth.yml"
_MARK = "Mark-synced | "
_ANSWERS = ("_slm_api_probe", "_slm_api_login")


def _read(rel: str) -> str:
    return (repo_root() / rel).read_text(encoding="utf-8")


def _mark_synced_tasks() -> list[dict]:
    plays = yaml.safe_load(_read(_PLAYBOOK))
    play = next(p for p in plays if p.get("name", "").startswith("Provision Phase 6.5"))
    return [t for t in play["tasks"] if t["name"].startswith(_MARK)]


def _module_args(task: dict, module: str) -> dict:
    """The task's module arguments, whether written short or as ``ansible.builtin.<module>``."""
    return task.get(module) or task["ansible.builtin." + module]


def _auth_task(fragment: str) -> dict:
    return next(t for t in yaml.safe_load(_read(_AUTH)) if fragment in t["name"])


def _bare_status_reads(text: str) -> list[str]:
    """Reads of an answer's ``.status`` that are not piped through ``default``."""
    names = "|".join(_ANSWERS)
    return [m.group(0) for m in re.finditer(rf"(?:{names})\.status(?!\s*\|\s*default)", text)]


def test_every_answer_status_read_tolerates_a_missing_status() -> None:
    assert not _bare_status_reads(_read(_AUTH) + _read(_PLAYBOOK))


def test_control_a_bare_status_read_is_detected() -> None:
    text = _read(_AUTH)
    bare = text.replace("(_slm_api_probe.status | default(0)) == 200", "_slm_api_probe.status == 200", 1)
    assert bare != text, "control did not change the task file"
    assert _bare_status_reads(bare)


def test_authentication_and_post_do_not_escalate_on_the_install_inventory() -> None:
    for fragment in ("Make a service token", "Ask whether the SLM accepts", "Log in with the admin password"):
        assert _auth_task(fragment).get("become") is False, fragment
    post = next(t for t in _mark_synced_tasks() if t["name"].startswith(_MARK + "POST to /api/code-sync/nodes/"))
    assert post.get("become") is False


def test_a_failed_authentication_is_reported_with_its_message() -> None:
    tasks = {t["name"]: t for t in _mark_synced_tasks()}
    warn = tasks[_MARK + "Warn if login failed (skip mark-synced gracefully)"]
    assert "slm_api_auth_msg" in _module_args(warn, "debug")["msg"]


def test_a_failed_answer_reports_its_shape_and_never_its_secrets() -> None:
    text = _module_args(_auth_task("shape of a failed answer"), "set_fact")["slm_api_auth_shape"]
    for field in ("keys() | list | sort", "_slm_api_login.msg", "_slm_api_login.module_stderr"):
        assert field in text, field
    tasks = {t["name"]: t for t in _mark_synced_tasks()}
    fail = tasks[_MARK + "Fail the strict (install) run when the node was not stamped (#18663)"]
    assert "slm_api_auth_shape" in _module_args(fail, "fail")["msg"]
    assert not re.search(r"_slm_api_login\.(json|content|headers|cookies)\b", text)


def test_no_message_prints_a_token_or_an_answer_body() -> None:
    printing = [
        t["name"]
        for t in [*_mark_synced_tasks(), *yaml.safe_load(_read(_AUTH))]
        if any(m in t for m in ("debug", "ansible.builtin.debug", "ansible.builtin.fail"))
        and re.search(r"slm_api_token\s*}}|_slm_api_(login|probe|mint)\.(json|content|stdout)", yaml.safe_dump(t))
    ]
    assert not printing
