# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The #22290 layer-boundary baseline only shrinks, compared with the base commit (#19283).

``tools/lint/check_layer_boundaries.py`` holds the counts exact against the tree; it cannot tell a
new violation listed in the same diff from an old one. This does: a raised count or a row the base
did not have fails. A moved or split file is a new row, as for the size ratchets (#22759): the
moved code is fixed, not re-listed. A base without the file is the guard's first landing.
"""

from __future__ import annotations

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_text, raised_entries

from tools.lint.check_layer_boundaries import BASELINE_REL, parse_layer_baseline

_KEY = ("autobot-backend/services/x.py", "imports-module")
_ROW = "autobot-backend/services/x.py\timports-module\t{}\n"


def rows_raised_over_base(now: str, base: str | None) -> dict:
    """Rows of *now* that are new or higher than in *base*; a base without the file allows all."""
    if base is None:
        return {}
    return raised_entries(parse_layer_baseline(now), parse_layer_baseline(base))


def test_the_layer_baseline_was_not_raised_against_the_base() -> None:
    now = (repo_root() / BASELINE_REL).read_text(encoding="utf-8")
    raised = rows_raised_over_base(now, base_text(repo_root(), BASELINE_REL))
    assert not raised, f"{BASELINE_REL} rose against the base, (base, now); it only goes down: {raised}"


def test_a_raised_count_fails() -> None:
    assert rows_raised_over_base(_ROW.format(2), _ROW.format(1)) == {_KEY: (1, 2)}


def test_a_new_row_fails() -> None:
    assert rows_raised_over_base(_ROW.format(1), "# header only\n") == {_KEY: (None, 1)}


def test_a_lowered_count_and_a_dropped_row_pass() -> None:
    assert rows_raised_over_base(_ROW.format(1), _ROW.format(2)) == {}
    assert rows_raised_over_base("", _ROW.format(2)) == {}


def test_a_baseline_absent_at_the_base_is_allowed() -> None:
    assert rows_raised_over_base(_ROW.format(1), None) == {}
