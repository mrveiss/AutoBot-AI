# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22000: `git -C dir` / `git -c x=y` no longer hide a commit or rebase from the two detectors."""

import time

import pytest
from repo_tests._isolated_git_detect import _SHELL_GIT
from repo_tests.branch_sync_workflow_test import _REBASE

HITS = [
    ("git -C dir {v}", True),
    ("git -c x=y {v}", True),
    ("git -C dir -c x=y {v}", True),
    ("git -cx=y {v}", True),
    ("git --no-pager {v}", True),
    ("git {v}", True),
    ("git -C {v}", False),  # `{v}` is the directory here
    ("git status {v}", False),
    ("digit {v}", False),
]


@pytest.mark.parametrize(("template", "hit"), HITS)
def test_shell_git_sees_commit_and_init_behind_options(template, hit):
    for verb in ("commit", "init"):
        assert bool(_SHELL_GIT.search(template.format(v=verb))) is hit


@pytest.mark.parametrize(("template", "hit"), HITS)
def test_rebase_is_seen_behind_options(template, hit):
    assert bool(_REBASE.search(template.format(v="rebase main"))) is hit


@pytest.mark.parametrize("pattern", [_SHELL_GIT, _REBASE])
def test_the_patterns_are_linear(pattern):
    for text in ("git " + "-c x=y " * 50_000 + "z", "git " + "-C -C " * 50_000 + "z", "git -" + "\x7f" * 50_000):
        start = time.perf_counter()
        pattern.search(text)
        assert time.perf_counter() - start < 2.0
