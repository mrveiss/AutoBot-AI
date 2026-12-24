# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every path the stack run sends to the full suite must also start the python suite (#23643).

``pipeline-scripts/targeted_scope.py`` picks what a stack run tests; ``.github/filters/python-paths.yml`` decides
whether it runs at all. A path on the first list and not on the second ran nothing: no suite, and no summary line
naming the trigger.

The two dialects differ: ``FULL_SUITE_GLOBS`` is ``fnmatch`` (``*`` crosses ``/``), the filter is paths-filter's
glob (``*`` stays in one segment, ``**`` crosses). The filter side is judged by ``_is_covered``, the one matcher
the python filter's guards share. ``TEST_SELECTION_FULL_GLOBS`` extras are a runtime value and are not judged.
"""

from __future__ import annotations

import fnmatch
import itertools
import sys
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests.python_filter_covers_its_guards_test import _filter_patterns, _is_covered

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

sys.path.insert(0, str(repo_root() / "pipeline-scripts"))
import targeted_scope as ts  # noqa: E402

#: What one ``fnmatch`` ``*`` is tried as: nothing, part of a name, and across a directory.
_STAR_FILLS = ("", "x", "x/y")


def _full_suite_paths(root: Path) -> list[str]:
    """Tracked files one of the full-suite globs matches."""
    try:
        tracked = tracked_paths(root)
    except EmptyEnumeration:
        return []
    return [p for p in tracked if any(fnmatch.fnmatch(p, g) for g in ts.FULL_SUITE_GLOBS)]


#: Pinned mid-window until the base has this declaration (#19676): 234 measured 2026-12-24.
REACH = declare(
    "full-suite-trigger-paths-23643",
    discover=_full_suite_paths,
    what="tracked paths that send a stack run to the full suite",
    floor=224,
    growth=20,
)


def _witnesses(glob: str) -> list[str]:
    """Paths *glob* matches under ``fnmatch``, tracked or not: a file added later is judged today."""
    head, *tails = glob.split("*")
    found = []
    for fills in itertools.product(_STAR_FILLS, repeat=len(tails)):
        path = head + "".join(fill + tail for fill, tail in zip(fills, tails))
        if path and not path.startswith("/") and not path.endswith("/") and "//" not in path:
            found.append(path)
    return found


def _missed(paths: list[str], patterns: list[str]) -> list[str]:
    return sorted({p for p in paths if not _is_covered(p, patterns)})


def test_every_tracked_full_suite_path_starts_the_python_suite() -> None:
    tracked = REACH.examined(repo_root())
    missed = _missed(tracked, _filter_patterns())
    assert not missed, "full-suite paths the python filter does not start the suite for:\n  " + "\n  ".join(missed)


def test_every_path_a_full_suite_glob_can_match_starts_the_python_suite() -> None:
    patterns = _filter_patterns()
    for glob in ts.FULL_SUITE_GLOBS:
        witnesses = _witnesses(glob)
        assert witnesses and all(fnmatch.fnmatch(w, glob) for w in witnesses), f"{glob}: no honest witness"
        missed = _missed(witnesses, patterns)
        assert not missed, f"{glob}: add the matching pattern to python-paths.yml; missed {missed}"


def test_control_a_filter_without_the_workflow_tree_is_reported() -> None:
    patterns = [p for p in _filter_patterns() if not p.startswith(".github/workflows/")]
    missed = _missed(_witnesses(".github/workflows/*"), patterns)
    assert ".github/workflows/x" in missed and ".github/workflows/x/y" in missed
