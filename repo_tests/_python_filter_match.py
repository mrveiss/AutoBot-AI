# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python-suite path filter and how it matches a path.

Split from `python_filter_covers_its_guards_test.py` at the file-size ceiling; the guard and its siblings share
this one matcher.
"""

from __future__ import annotations

import fnmatch
import re

import pytest
from repo_tests._paths import repo_root

yaml = pytest.importorskip("yaml")

_REPO_ROOT = repo_root()
_FILTER = _REPO_ROOT / ".github" / "filters" / "python-paths.yml"


def _filter_patterns() -> list[str]:
    document = yaml.safe_load(_FILTER.read_text(encoding="utf-8"))
    assert isinstance(document, dict) and "python" in document, f"{_FILTER} lost its `python` key"
    return [str(pattern) for pattern in document["python"]]


#: One glob token, tried in this order: a `**/` that opens a segment (zero or more directories), a
#: trailing `/**` (the subtree and the directory itself), a pattern that is only `**`, any other
#: `**` (inside a segment, so it is a plain `*`), then `*` and `?`.
_GLOB_TOKEN = re.compile(
    r"(?P<lead>(?<![^/])\*\*/)|(?P<tail>/\*\*\Z)|(?P<whole>\A\*\*\Z)|(?P<mid>\*\*)|(?P<star>\*)|(?P<one>\?)"
)
_GLOB_REGEX = {
    "lead": "(?:.*/)?",
    "tail": "(?:/.*)?",
    "whole": ".*",
    "mid": "[^/]*",
    "star": "[^/]*",
    "one": "[^/]",
}


def _double_star_regex(pattern: str) -> re.Pattern[str]:
    """The regex for a pattern containing `**`, with `*` and `?` confined to one segment.

    Only a trailing `/**` covers a whole subtree, and `**/` spans zero or more directories; a `*`
    after either is still a single-segment `*`, so `**/requirements*.txt` does not cover
    `a/b/requirements/c.txt` (#21555). Every other character is literal. Dot-files match like any
    other name: agreement with the CI action's dot default is not established from the repository.
    """
    out, last = [], 0
    for token in _GLOB_TOKEN.finditer(pattern):
        out.append(re.escape(pattern[last : token.start()]))
        out.append(_GLOB_REGEX[token.lastgroup])
        last = token.end()
    out.append(re.escape(pattern[last:]))
    return re.compile("".join(out))


def _is_covered(path: str, patterns: list[str]) -> bool:
    """Whether the filter runs the suite for a change to *path*.

    `**/*.py` covers every Python file wherever it lives, which is why a tree
    full of modules is not at risk merely because a guard names one. The gap is
    the NON-Python input: a role default, a Dockerfile, a service template, a
    shell script. Those are covered only if a pattern names the file or its
    tree explicitly.
    """
    if path.endswith(".py"):
        return True
    for pattern in patterns:
        if pattern == path:
            return True
        if "**" in pattern:
            if _double_star_regex(pattern).fullmatch(path):
                return True
            continue
        # A pattern with no `**` is single-segment per `*`, as in the real filter: `docs/*.md`
        # must not "cover" `docs/a/b.md` just because fnmatch's `*` crosses `/` (#17930).
        if path.count("/") == pattern.count("/") and fnmatch.fnmatch(path, pattern):
            return True
    return False
