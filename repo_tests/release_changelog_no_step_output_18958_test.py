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

from tools.lint._comment_syntax import code_text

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
    code = code_text(step.get("run", ""), name="step.sh", strip_trailing=True)
    if not re.search(r"git-cliff\"?\s.*--offline", code):
        found.append("the full-history run is not --offline, so it pages the GitHub API for all history")
    env = step.get("env") or {}
    if "GITHUB_TOKEN" in env or "GITHUB_REPO" in env:
        found.append("the step passes GitHub credentials/repo env that enable remote metadata")
    if sid and re.search(rf"steps\.{re.escape(sid)}\.outputs", text):
        found.append("a later expression reads the step's outputs")
    return found


def test_the_full_history_step_does_not_export_its_content():
    assert _violations(WORKFLOW.read_text(encoding="utf-8")) == []


def test_the_step_writes_the_file_with_a_checksum_pinned_cli():
    step = next(s for s in _steps(WORKFLOW.read_text(encoding="utf-8")) if s.get("name") == STEP_NAME)
    assert "--output CHANGELOG.md" in step["run"]
    assert "--offline" in step["run"]
    assert _violations(WORKFLOW.read_text(encoding="utf-8")) == []
    assert "sha256sum -c" in step["run"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", step["env"]["CLIFF_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", step["env"]["CLIFF_SHA256"])


def _extract_in_runner_temp(run: str) -> bool:
    """True when the CLI is extracted straight into $RUNNER_TEMP (collides with the action)."""
    return bool(re.search(r'-C\s+"?\$\{?RUNNER_TEMP\}?"?(\s|$)', run))


def test_the_cli_is_extracted_into_a_dedicated_directory():
    step = next(s for s in _steps(WORKFLOW.read_text(encoding="utf-8")) if s.get("name") == STEP_NAME)
    run = step["run"]
    assert 'mktemp -d "${RUNNER_TEMP}/cliff-bin.' in run
    assert '-C "$CLIFF_DIR"' in run
    assert '"${CLIFF_DIR}/git-cliff" --offline --config' in run
    assert not _extract_in_runner_temp(run)


def test_the_guard_flags_extraction_into_runner_temp():
    old = 'tar -xzf "${RUNNER_TEMP}/a.tgz" -C "$RUNNER_TEMP" --strip-components=1 x'
    assert _extract_in_runner_temp(old)
    assert not _extract_in_runner_temp('tar -xzf a.tgz -C "$CLIFF_DIR" --strip-components=1 x')


def test_the_guard_flags_the_action_form_that_failed_run_46541435935():
    broken = """
jobs:
  release:
    steps:
      - name: Update CHANGELOG.md (full history index)
        uses: orhun/git-cliff-action@a9a95522b26fe6403f7bb24031f21fb573d0f5ff
        with: {config: cliff.toml}
"""
    assert any("uses the git-cliff action" in f for f in _violations(broken))


def test_the_guard_flags_a_consumer_of_the_steps_outputs():
    consumed = """
jobs:
  release:
    steps:
      - name: Update CHANGELOG.md (full history index)
        id: idx
        run: git-cliff --offline --output CHANGELOG.md
      - name: Use it
        run: echo ${{ steps.idx.outputs.content }}
"""
    assert any("reads the step's outputs" in f for f in _violations(consumed))


def test_the_guard_flags_the_full_history_run_with_remote_metadata_that_403d_run_47510148160():
    old = """
jobs:
  release:
    steps:
      - name: Update CHANGELOG.md (full history index)
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          GITHUB_REPO: ${{ github.repository }}
        run: git-cliff --config cliff.toml --verbose --output CHANGELOG.md
"""
    found = _violations(old)
    assert any("--offline" in f for f in found)
    assert any("credentials" in f for f in found)
