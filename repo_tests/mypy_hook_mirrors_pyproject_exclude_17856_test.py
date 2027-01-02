# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pre-commit mypy hooks skip what ``[tool.mypy].exclude`` skips (#17856).

mypy applies ``exclude`` only to files it discovers, never to files named on the
command line -- and pre-commit names every changed file. So touching
``autobot_shared/ssot_config_test.py`` ran strict mypy over a file the config
excludes and failed on 36 pre-existing ``_env_file`` call-arg errors. Each hook's
own ``exclude`` must therefore match every file the pyproject patterns exclude.
"""

from __future__ import annotations

import re
import tomllib

import pytest
import yaml
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import strip_trailing_comment
from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()

#: Patterns for an untracked link the checkout hook creates, by the command that creates it (#15345). No
#: tracked file can match one, and pre-commit never names a file under it.
_HOOK_LINK_PATTERNS = {"^autobot-backend/backend/": "ln -s . backend"}


def _mypy_hooks() -> list[dict]:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    hooks = [h for repo in config["repos"] for h in repo.get("hooks", []) if h.get("id") == "mypy"]
    assert hooks, "no mypy hook found -- the guard would be vacuous"
    return hooks


def _pyproject_excludes() -> list[str]:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["tool"]["mypy"]["exclude"]


def _excluded_tracked_files() -> dict[str, list[str]]:
    """Every tracked .py file each pyproject pattern excludes -- real files, not samples."""
    files = tracked_paths(_ROOT, "*.py")
    return {p: [f for f in files if re.search(p, f)] for p in _pyproject_excludes()}


def test_every_pyproject_pattern_excludes_a_real_file() -> None:
    """A pattern matching nothing tracked is checked against nothing -- say so instead."""
    for pattern, matched in _excluded_tracked_files().items():
        if pattern in _HOOK_LINK_PATTERNS:
            continue
        assert (
            matched
        ), f"{pattern!r} excludes no tracked .py file: retire it from pyproject or this guard checks nothing for it"


def _runs(script: str, command: str) -> bool:
    """True if a line of *script* is *command* itself, a comment after it or not; a commented-out line is not."""
    return command in (strip_trailing_comment(line, ("#",), escapes=True).strip() for line in script.splitlines())


def test_a_commented_out_command_does_not_count_as_run() -> None:
    assert _runs("if true; then\n    ln -s . backend\nfi\n", "ln -s . backend")
    assert _runs("ln -s . backend  # restore the self-link\n", "ln -s . backend")
    assert not _runs("if true; then\n    # ln -s . backend\nfi\n", "ln -s . backend")


def test_every_hook_link_pattern_still_names_a_link_the_checkout_hook_creates() -> None:
    """The exemption above goes with its cause: no link creation or no pattern, no exemption."""
    hook = (_ROOT / "scripts" / "hooks" / "post-checkout").read_text(encoding="utf-8")
    for pattern, command in _HOOK_LINK_PATTERNS.items():
        assert pattern in _pyproject_excludes(), f"{pattern!r} is no longer in pyproject: drop its entry"
        assert _runs(hook, command), f"post-checkout no longer runs {command!r}: retire {pattern!r}"


@pytest.mark.parametrize("hook", _mypy_hooks(), ids=lambda h: h.get("name", "mypy"))
def test_hook_skips_every_tracked_file_pyproject_skips(hook):
    files, exclude = re.compile(hook["files"]), re.compile(hook.get("exclude", r"(?!)"))
    for pattern, matched in _excluded_tracked_files().items():
        leaked = [f for f in matched if files.search(f) and not exclude.search(f)]
        assert not leaked, f"{hook['name']} would type-check {leaked[:3]}, which pyproject excludes via {pattern!r}"
