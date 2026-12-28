# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The #22290 layer-boundary baseline only shrinks, compared with the base commit (#19283).

``tools/lint/check_layer_boundaries.py`` holds the counts exact against the tree; it cannot tell a
new violation listed in the same diff from an old one. This does: a raised count or a row the base
did not have fails. A moved or split file is a new row, as for the size ratchets (#22759): the
moved code is fixed, not re-listed. A base with neither the checker nor the baseline is the guard's
first landing; a base with only one of them means the other moved without its old path listed here.

A rule the base does not have (added or renamed) is a widening of the detector: its rows are frozen
once, as a recorded exception (``docs/developer/RATCHET_BASELINES.md``, #19885), by naming it in
:data:`FIRST_FREEZE`. A retired rule's rows at the base are ignored.
"""

from __future__ import annotations

import pytest
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import base_commit, base_text, literal_in, raised_entries

from tools.lint.check_layer_boundaries import BASELINE_REL, ENV_RULE, parse_layer_baseline

#: The baseline's and the checker's paths, newest first; a move adds the new one and keeps the old.
BASELINE_HOMES = (BASELINE_REL,)
CHECKER_HOMES = ("tools/lint/check_layer_boundaries.py",)

#: Rule added after the first landing -> the owner's decision to freeze it. Inert once the base has the rule.
FIRST_FREEZE: dict[str, str] = {}

_KEY = ("autobot-backend/services/x.py", "imports-module")
_ROW = "autobot-backend/services/x.py\timports-module\t{}\n"
_CHECKER = 'ENV_RULE = "env-read-outside-ssot"\nRULES: dict = {"imports-module": (("base", None), "module")}\n'


def _rules_in(checker: str) -> set[str]:
    return {*literal_in(checker, "RULES"), literal_in(checker, "ENV_RULE")}


def rows_raised_over_base(now: str, base: str | None, checker: str | None, frozen: dict[str, str]) -> dict:
    """Rows of *now* that are new or higher than in *base*, first freezes of new rules excepted."""
    if base is None and checker is None:
        return {}
    assert base is not None and checker is not None, (
        "the base has the layer guard but not both its files at the known paths: a move must list the "
        "old path in BASELINE_HOMES / CHECKER_HOMES"
    )
    new_rules = set(frozen) - _rules_in(checker)
    raised = raised_entries(parse_layer_baseline(now), parse_layer_baseline(base, known_rules=None))
    return {key: change for key, change in raised.items() if key[1] not in new_rules}


def _at_base(homes: tuple[str, ...], sha: str) -> str | None:
    texts = (base_text(repo_root(), rel, sha) for rel in homes)
    return next((text for text in texts if text is not None), None)


def test_the_layer_baseline_was_not_raised_against_the_base() -> None:
    now = (repo_root() / BASELINE_REL).read_text(encoding="utf-8")
    sha = base_commit(repo_root())
    raised = rows_raised_over_base(now, _at_base(BASELINE_HOMES, sha), _at_base(CHECKER_HOMES, sha), FIRST_FREEZE)
    assert not raised, f"{BASELINE_REL} rose against the base, (base, now); it only goes down: {raised}"


def test_the_checker_still_states_its_rules_as_literals() -> None:
    checker = (repo_root() / CHECKER_HOMES[0]).read_text(encoding="utf-8")
    assert ENV_RULE in _rules_in(checker) and "imports-module" in _rules_in(checker)


def test_a_raised_count_fails() -> None:
    assert rows_raised_over_base(_ROW.format(2), _ROW.format(1), _CHECKER, {}) == {_KEY: (1, 2)}


def test_a_new_row_fails() -> None:
    assert rows_raised_over_base(_ROW.format(1), "# header only\n", _CHECKER, {}) == {_KEY: (None, 1)}


def test_a_lowered_count_and_a_dropped_row_pass() -> None:
    assert rows_raised_over_base(_ROW.format(1), _ROW.format(2), _CHECKER, {}) == {}
    assert rows_raised_over_base("", _ROW.format(2), _CHECKER, {}) == {}


def test_a_retired_rule_at_the_base_is_ignored() -> None:
    base = _ROW.format(1) + "autobot-backend/services/x.py\tretired-rule\t3\n"
    assert rows_raised_over_base(_ROW.format(1), base, _CHECKER, {}) == {}


def test_the_current_file_may_not_name_an_unknown_rule() -> None:
    with pytest.raises(Exception, match="malformed"):
        parse_layer_baseline("a.py\tretired-rule\t3\n")


@pytest.mark.parametrize(
    ("frozen", "expected"),
    [
        pytest.param({}, {("a.py", "imports-api"): (None, 2)}, id="unrecorded"),
        pytest.param({"imports-api": "owner decision"}, {}, id="recorded"),
    ],
)
def test_a_new_rule_is_frozen_only_when_recorded(frozen: dict[str, str], expected: dict) -> None:
    assert rows_raised_over_base("a.py\timports-api\t2\n", "", _CHECKER, frozen) == expected


def test_a_recorded_freeze_is_inert_once_the_base_has_the_rule() -> None:
    frozen = {"imports-module": "owner decision"}
    assert rows_raised_over_base(_ROW.format(2), _ROW.format(1), _CHECKER, frozen) == {_KEY: (1, 2)}


def test_a_first_landing_is_allowed() -> None:
    assert rows_raised_over_base(_ROW.format(1), None, None, {}) == {}


@pytest.mark.parametrize(
    ("base", "checker"),
    [
        pytest.param(None, _CHECKER, id="baseline-moved"),
        pytest.param(_ROW.format(1), None, id="checker-moved"),
    ],
)
def test_a_moved_file_is_not_a_first_landing(base: str | None, checker: str | None) -> None:
    with pytest.raises(AssertionError, match="old path"):
        rows_raised_over_base(_ROW.format(1), base, checker, {})
