# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One spelling of "the repository root" for every guard in ``repo_tests`` (#15925).

161 bindings across 37 distinct expressions used to answer this question
independently. That is not a tidiness problem: ``python_filter_covers_its_guards_test.py``
answers "which trees does this guard read" by *pattern-matching the root binding*,
so every spelling nobody thought of is a guard the coverage instrument cannot see.
Keyed on the identifier ``_REPO_ROOT`` it saw 46 of 131; re-keyed on
``Path(__file__).resolve().parents[N]`` it missed the 12 writing
``.resolve().parent.parent``. Both fixes chase a convention nothing enforces.
With one call, detecting what a guard reads is a search for that call.

**This module is an anchor, not an algorithm.** The algorithm is
:func:`autobot_shared.paths.git_repo_root`, which asks git with
:func:`~autobot_shared.paths.scrubbed_git_env` applied so an inherited hook
environment cannot redirect the answer. Re-deriving the root here would fork the
concept — the thing this issue exists to stop. What this module adds is the one
thing that function cannot supply: *which directory to ask from*.

That matters more than it looks. ``git_repo_root()`` with no argument asks from
the **process working directory**, while every binding it replaces was relative
to the guard's own ``__file__``. Under pytest those usually agree, and when they
disagree — a run from a subdirectory, a worktree, a tmpdir — the cwd-relative
answer is silently a different checkout. This module anchors on its own location
(the directory it asks from) instead, and since every guard lives beside it, one
anchor serves all of them.

Git answers when git can (it is what makes a worktree or a nested checkout
resolve to the *right* tree), and the canonical marker walk,
:func:`autobot_shared.paths.resolve_project_root` from this file's directory,
answers when it cannot (#18101: no function climbs to the root by its own file
depth). In a checkout that walk stops at the same directory all 161 bindings
computed, so no guard is worse off than it was, and it needs no subprocess.

Fail-closed belongs one level up, not here. A guard that cannot *enumerate*
tracked files has inspected nothing and must say so (#15176, #15777) — but
"where is the tree" is not that question, and raising it at import time takes
the whole module down before any test can skip. `promtool_rules_test.py` proves
the point: it runs a subprocess with `git` stripped from `PATH` to check that a
developer machine still SKIPS, and a git-only root turned that skip into an
import-time crash.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from autobot_shared.paths import GitRepoRootUnavailable, git_repo_root, resolve_project_root

__all__ = ["GitRepoRootUnavailable", "repo_root"]


@lru_cache(maxsize=1)
def repo_root() -> Path:
    """The root of the checkout this file belongs to, resolved.

    Asks git first, so a worktree or a nested checkout resolves to its own
    tree. Falls back to the canonical marker walk from this file's directory
    when git cannot answer — in a checkout, the same root the hand-rolled
    bindings computed, and reachable with no subprocess.
    """
    # `.resolve()` because `git rev-parse` returns whatever path it was reached
    # by, and callers compare roots to `Path(...).resolve()` results. Two spellings
    # of one directory compare unequal, and the failure is a guard quietly
    # covering nothing rather than an error.
    anchor = Path(__file__).resolve()
    try:
        return git_repo_root(anchor.parent).resolve()
    except GitRepoRootUnavailable:
        # No git (a test strips it from PATH): the `.git` + `autobot_shared` markers still sit at the
        # tree root, so the one resolver finds it. An AUTOBOT_PROJECT_ROOT override is honoured: one naming
        # a non-checkout is returned as named, one naming a different checkout raises rather than
        # answering for the wrong tree (#18101).
        return resolve_project_root(anchor.parent).resolve()
