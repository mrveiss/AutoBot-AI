# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A staged router or schema change regenerates api.ts before push (#21728).

``scripts/regen-generated-api-types.sh`` runs the generated-types gate's own recipe offline, and two
pre-commit hooks run it when a file that shapes the main or SLM schema is staged. These tests pin the
three things that can drift apart: the hooks exist and call the script, the script runs the same dump
and openapi-typescript commands as the gate, and the hooks' file filters reach real router files while
leaving tests out.
"""

from __future__ import annotations

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_SCRIPT = "scripts/regen-generated-api-types.sh"
_GATE = ".github/workflows/_gate-generated-types.yml"
_HOOKS = {"regen-generated-api-types-main": "main", "regen-generated-api-types-slm": "slm"}
# Each recipe fragment must appear in both the gate and the script, or the hook and CI disagree.
_RECIPE = (
    "scripts/audit_api_wiring.py --dump-openapi",
    "--no-websocket-paths",
    "scripts/audit_api_wiring.py --dump-slm-openapi",
    "x-websocket-paths",
    "sort_keys=True",
    "openapi-typescript",
    "-o src/types/generated/api.ts --additional-properties",
)


def _hooks() -> dict[str, dict]:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    return {h["id"]: h for repo in config["repos"] for h in repo["hooks"] if h["id"] in _HOOKS}


def test_both_hooks_run_the_script_for_their_target() -> None:
    hooks = _hooks()
    assert set(hooks) == set(_HOOKS), f"missing pre-commit hooks: {set(_HOOKS) - set(hooks)}"
    for hook_id, target in _HOOKS.items():
        hook = hooks[hook_id]
        assert hook["entry"].split() == [_SCRIPT, target], hook_id
        assert hook["language"] == "script" and hook["pass_filenames"] is False, hook_id
        assert hook["stages"] == ["pre-commit"], f"{hook_id}: pushes skip pre-push, so it must run at commit"


@pytest.mark.parametrize("fragment", _RECIPE)
def test_the_script_runs_the_gates_recipe(fragment: str) -> None:
    gate = (_ROOT / _GATE).read_text(encoding="utf-8")
    script = (_ROOT / _SCRIPT).read_text(encoding="utf-8")
    assert fragment in gate, f"the gate no longer runs {fragment!r}; update {_SCRIPT} to match it"
    assert fragment in script, f"{_SCRIPT} does not run the gate's {fragment!r}"


@pytest.mark.parametrize(
    ("hook_id", "path", "fires"),
    [
        ("regen-generated-api-types-main", "autobot-backend/api/analytics.py", True),
        ("regen-generated-api-types-main", "scripts/audit_api_wiring.py", True),
        ("regen-generated-api-types-main", "autobot-backend/api/analytics_code_test.py", False),
        ("regen-generated-api-types-slm", "autobot-slm-backend/main.py", True),
        ("regen-generated-api-types-slm", "autobot-slm-backend/api/_post_sync_plan.py", True),
        ("regen-generated-api-types-slm", "autobot-backend/api/analytics.py", False),
    ],
)
def test_the_file_filter_reaches_router_files_and_skips_tests(hook_id: str, path: str, fires: bool) -> None:
    assert (_ROOT / path).is_file(), f"fixture path {path} is gone; pick a current one"
    hook = _hooks()[hook_id]
    matched = bool(re.search(hook["files"], path)) and not re.search(hook.get("exclude", "^$"), path)
    assert matched is fires, f"{hook_id} on {path}: expected fires={fires}"
