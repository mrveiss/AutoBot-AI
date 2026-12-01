# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The full-history changelog step must not export its content as a step output (#18958).

orhun/git-cliff-action always exports the generated changelog as the `content`
output. For the full history that exceeds the Actions object-size limit and the
step fails ("Maximum object size exceeded") after the file was written. The step
therefore runs the pinned CLI, and nothing may consume its outputs.
"""

import re

import yaml
from repo_tests._paths import repo_root

WORKFLOW = repo_root() / ".github" / "workflows" / "release.yml"
STEP_NAME = "Update CHANGELOG.md (full history index)"
CLIFF_ACTION = "orhun/git-cliff-action"


def _steps(text: str) -> list:
    return yaml.safe_load(text)["jobs"]["release"]["steps"]


def _violations(text: str) -> list:
    """Reasons the full-history step could export its content; empty when safe."""
    steps = _steps(text)
    step = next((s for s in steps if s.get("name") == STEP_NAME), None)
    if step is None:
        return ["the full-history changelog step is missing"]
    found = []
    if CLIFF_ACTION in step.get("uses", ""):
        found.append("the step uses the git-cliff action, which always exports `content`")
    sid = step.get("id")
    if sid and re.search(rf"steps\.{re.escape(sid)}\.outputs", text):
        found.append("a later expression reads the step's outputs")
    return found


def test_the_full_history_step_does_not_export_its_content():
    assert _violations(WORKFLOW.read_text(encoding="utf-8")) == []


def test_the_step_writes_the_file_with_a_checksum_pinned_cli():
    step = next(s for s in _steps(WORKFLOW.read_text(encoding="utf-8")) if s.get("name") == STEP_NAME)
    assert "--output CHANGELOG.md" in step["run"]
    assert "sha256sum -c" in step["run"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", step["env"]["CLIFF_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", step["env"]["CLIFF_SHA256"])


def test_the_guard_flags_the_action_form_that_failed_run_46541435935():
    broken = """
jobs:
  release:
    steps:
      - name: Update CHANGELOG.md (full history index)
        uses: orhun/git-cliff-action@a9a95522b26fe6403f7bb24031f21fb573d0f5ff
        with: {config: cliff.toml}
"""
    assert _violations(broken)


def test_the_guard_flags_a_consumer_of_the_steps_outputs():
    consumed = """
jobs:
  release:
    steps:
      - name: Update CHANGELOG.md (full history index)
        id: idx
        run: git-cliff --output CHANGELOG.md
      - name: Use it
        run: echo ${{ steps.idx.outputs.content }}
"""
    assert _violations(consumed)
