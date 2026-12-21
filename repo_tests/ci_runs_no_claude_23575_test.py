# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23575: CI runs mechanical checks only; no file under .github/workflows or .github/actions calls Claude Code."""

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ROOTS = (".github/workflows", ".github/actions")
_SUFFIXES = {".yml", ".yaml", ".sh", ".py", ".js", ".mjs", ".ts"}

#: Each way a CI file installs, invokes or authenticates Claude Code.
_CLAUDE_USE = re.compile(
    r"claude\s+-p\b|@anthropic-ai/claude-code|claude-code-action|CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY"
)


def _offenders(root: Path) -> list[str]:
    found = []
    for sub in _ROOTS:
        base = root / sub
        for path in sorted(base.rglob("*")) if base.is_dir() else []:
            if path.is_file() and path.suffix in _SUFFIXES:
                for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if _CLAUDE_USE.search(line):
                        found.append(f"{path.relative_to(root).as_posix()}:{no}")
    return found


def test_no_ci_file_installs_or_invokes_claude_code() -> None:
    assert (
        _offenders(_REPO_ROOT) == []
    ), "CI is mechanical only (#23575): security review runs in sessions through the secreview skill"


def test_the_detector_finds_each_form_and_passes_a_clean_tree(tmp_path: Path) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "clean.yml").write_text("steps:\n  - run: pytest -q\n", encoding="utf-8")
    assert _offenders(tmp_path) == [], "contrast: a mechanical workflow is clean"
    forms = [
        "npm install -g @anthropic-ai/claude-code@2",
        'claude -p "review"',
        "uses: anthropics/claude-code-action@v1",
        "T: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}",
        "K: ${{ secrets.ANTHROPIC_API_KEY }}",
    ]
    for i, form in enumerate(forms):
        (wf / f"bad{i}.yml").write_text(f"steps:\n  - run: {form}\n", encoding="utf-8")
    action = tmp_path / ".github" / "actions" / "x"
    action.mkdir(parents=True)
    (action / "action.yml").write_text("runs:\n  steps:\n    - run: claude -p hi\n", encoding="utf-8")
    assert len(_offenders(tmp_path)) == len(forms) + 1
