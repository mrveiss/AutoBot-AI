# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23575: CI runs mechanical checks only; no file under .github/workflows or .github/actions calls Claude Code."""

import re
from pathlib import Path

from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment

_REPO_ROOT = repo_root()
_ROOTS = (".github/workflows", ".github/actions")

#: Each way a CI file installs, invokes or authenticates Claude Code.
_CLAUDE_USE = re.compile(r"@anthropic-ai/claude-code|claude-code-action|CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY")
#: A bare ``claude`` CLI in command position (line start, after ``run:``, ``;``, ``&&``, ``|``, ``(``, ``sudo``) with a flag,
#: or any ``npx claude``. The word in a comment, a name or prose is not a call.
_CLAUDE_CLI = re.compile(
    r"claude\s+(?:-p|--print)\b|(?:^|[;&|(]\s*|\bsudo\s+|\bexec\s+)claude(?:\s+-{1,2}[A-Za-z]|\s*$)|\bnpx\s+(?:(?:-y|--yes)\s+)?claude\b"
)


def _code(line: str) -> str:
    """The line without a leading ``- run:`` / ``run:`` key and without a comment."""
    text = re.sub(r"^\s*(?:-\s+)?(?:run:\s*[|>]?-?\s*)?", "", line)
    return strip_trailing_comment(text, ("#",))


def _offenders(root: Path) -> list[str]:
    found = []
    for sub in _ROOTS:
        base = root / sub
        for path in sorted(base.rglob("*")) if base.is_dir() else []:
            if not path.is_file():
                continue
            for no, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if _CLAUDE_USE.search(line) or _CLAUDE_CLI.search(_code(line)):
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


def test_a_bare_cli_call_in_any_file_type_is_caught_and_prose_is_not(tmp_path: Path) -> None:
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    prose = [
        "# claude --print would be wrong here",
        "name: Claude trailer check",
        "  run: echo 'no Co-authored-by: Claude trailers'",
        "  - run: grep -viE 'Generated with .?Claude' msg",
        "  # npx claude is banned",
    ]
    (wf / "prose.yml").write_text("\n".join(prose) + "\n", encoding="utf-8")
    assert _offenders(tmp_path) == [], "contrast: the word in a comment, a name or a string is not a call"
    calls = [
        "claude --print hi",
        "- run: claude -p hi",
        "run: npx claude review",
        "x && claude --model y",
        "npx -y claude",
    ]
    for i, call in enumerate(calls):
        (wf / f"call{i}.sh").write_text(f"#!/bin/sh\n{call}\n", encoding="utf-8")
    (wf / "noext").write_text("claude --print x\n", encoding="utf-8")
    assert len(_offenders(tmp_path)) == len(calls) + 1
