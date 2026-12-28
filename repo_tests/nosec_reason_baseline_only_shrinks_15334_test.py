# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The list of suppressions without a reason gains no entry against the merge base (#15334).

``scripts/check_nosec_format.py`` compares the list with the tree, so a new suppression entered by hand would pass
there. Compared by line text, as the checker does: a line that moved to another file is no new entry.
"""

from __future__ import annotations

from collections import Counter

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_text

from tools.lint._comment_syntax import strip_trailing_comment

_BASELINE_REL = "pipeline-scripts/nosec_reason_baseline.txt"


def _line_texts(baseline: str) -> Counter[str]:
    # Only a whole-line comment goes: an entry quotes a suppression, so the text after its `#` is part of the entry.
    entries = (line for line in baseline.splitlines() if strip_trailing_comment(line, ("#",)).strip())
    return Counter(entry.partition(": ")[2] for entry in entries)


def _gained(now: str, base: str) -> list[str]:
    return sorted((_line_texts(now) - _line_texts(base)).elements())


def test_the_list_gained_no_entry_against_the_base() -> None:
    base = base_text(repo_root(), _BASELINE_REL)
    if base is None:
        return  # the list is new at this base; nothing to compare against yet
    gained = _gained((repo_root() / _BASELINE_REL).read_text(encoding="utf-8"), base)
    assert not gained, f"give each of these suppressions a reason instead of listing it: {gained}"


def test_an_added_entry_and_a_second_equal_one_are_seen_and_a_moved_one_is_not() -> None:
    base = "# head\na.py: x()\n"
    assert _gained("a.py: x()\nb.py: y()\n", base) == ["y()"]
    assert _gained("a.py: x()\nb.py: x()\n", base) == ["x()"]
    assert _gained("moved.py: x()\n", base) == [] and _gained("", base) == []


def test_the_text_after_the_comment_mark_of_an_entry_is_compared() -> None:
    base = "a.py: x()  # nosec B101\n"
    assert _gained("a.py: x()  # nosec B102\n", base) == ["x()  # nosec B102"]
