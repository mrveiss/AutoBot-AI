# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The landing run reports the headroom of every absolute ratchet on the tree that lands (#17925).

The synthetic cases drive one declaration to one-under, exactly-at and one-over its ceiling and require three
different verdicts; the exactly-at case is the one that passed unnoticed on the day this was filed. The live case
measures every registered declaration on this tree, writes the table to the job summary and, where the reach audit
is enforced (a landing stack tip, #22110), fails on a ceiling this tree crosses (an inherited breach is reported only).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest
from repo_tests import _reach_base
from repo_tests._guard_import import import_every_guard
from repo_tests._ratchet_base import BaseUnavailable
from repo_tests._ratchet_headroom import (
    ALREADY_BREACHING,
    AT_CEILING,
    NOT_EVALUATED,
    OK,
    WOULD_BREACH,
    Verdict,
    breaching_rows,
    ceiling_of,
    classify,
    evaluate_reach,
    import_failure_rows,
    render,
)
from repo_tests._reach import REGISTRY, Reach, staleness_enforced


def _declaration(
    name: str, population: int, *, floor: int = 10, growth: int = 0, skips: int = 2, fraction=None
) -> Reach:
    """A free-standing declaration (never registered) over a fixed population; ``growth=0`` keeps its ceiling."""
    return Reach(
        name=name,
        discover=lambda _root: list(range(population)),
        pinned_floor=0 if fraction else floor,
        what="synthetic items",
        growth=0 if fraction else growth,
        skips=0 if fraction else skips,
        min_fraction=fraction,
    )


def _no_base(_reach: object) -> int:
    raise AssertionError("the base is read only when the ceiling is crossed")


def test_the_ceiling_is_floor_plus_skips_plus_growth() -> None:
    assert ceiling_of(10000, 0, 1000) == 11000, "the declaration of #17297: floor=10000, growth=1000"
    assert ceiling_of(10, 3, 2) == 15


def test_one_under_exactly_at_and_one_over_the_ceiling_have_three_different_verdicts(tmp_path: Path) -> None:
    ceiling = ceiling_of(10, 2, 0)
    under = evaluate_reach(_declaration("synthetic-under", ceiling - 1), tmp_path, _no_base)
    at = evaluate_reach(_declaration("synthetic-at", ceiling), tmp_path, _no_base)
    over = evaluate_reach(_declaration("synthetic-over", ceiling + 1), tmp_path, lambda _r: ceiling)
    assert (under.verdict.value, at.verdict.value, over.verdict.value) == (OK, AT_CEILING, WOULD_BREACH)
    assert (under.headroom, at.headroom, over.headroom) == (1, 0, -1), "headroom 0 is visible before -1"
    assert breaching_rows([under, at, over]) == [over], "only the tree that crosses the line fails"


def test_a_breach_the_base_already_had_is_reported_not_blamed(tmp_path: Path) -> None:
    row = evaluate_reach(_declaration("synthetic-inherited", 13), tmp_path, lambda _r: 13)
    assert row.verdict.value == ALREADY_BREACHING and row.base_count == 13 and row.headroom == -1
    assert breaching_rows([row]) == []


def test_a_base_within_the_ceiling_makes_the_tip_the_cause(tmp_path: Path) -> None:
    row = evaluate_reach(_declaration("synthetic-caused", 13), tmp_path, lambda _r: 12)
    assert row.verdict.value == WOULD_BREACH and row.base_count == 12


def test_a_breach_whose_base_cannot_be_read_is_not_cleared(tmp_path: Path) -> None:
    def unreadable(_reach: object) -> int:
        raise RuntimeError("no base")

    row = evaluate_reach(_declaration("synthetic-no-base", 13), tmp_path, unreadable)
    assert row.verdict is Verdict.WOULD_BREACH and "base unreadable" in row.reason
    assert breaching_rows([row]) == [row]


def test_declarations_with_no_absolute_ceiling_are_named_not_counted_clean(tmp_path: Path) -> None:
    relative = evaluate_reach(_declaration("synthetic-relative", 5, fraction=0.5), tmp_path, _no_base)
    computed = evaluate_reach(_declaration("synthetic-computed", 5, floor=0), tmp_path, _no_base)
    assert relative.verdict.value == computed.verdict.value == NOT_EVALUATED
    report = render([relative, computed, evaluate_reach(_declaration("synthetic-at-2", 12), tmp_path, _no_base)])
    assert (
        "- `synthetic-relative`: relative" in report
        and "- `synthetic-computed`: floor computed from the base" in report
    )
    assert "| synthetic-at-2 | at-ceiling | 12 | 12 | 0 |" in report
    assert "1 absolute, 2 not evaluated" in report


def test_a_pin_the_base_can_bound_has_no_ceiling(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: 500)
    row = evaluate_reach(_declaration("synthetic-lower-limit", 500, growth=2), tmp_path, _no_base)
    assert row.verdict.value == NOT_EVALUATED and "#23800" in row.reason


def test_a_pin_the_base_cannot_bound_keeps_its_ceiling(tmp_path: Path, monkeypatch) -> None:
    def unavailable(_reach: object) -> int:
        raise BaseUnavailable("new in this commit")

    monkeypatch.setattr(_reach_base, "base_population", unavailable)
    row = evaluate_reach(_declaration("synthetic-new-pin", 15, growth=2), tmp_path, lambda _r: 12)
    assert (row.verdict.value, row.ceiling, row.headroom) == (WOULD_BREACH, 14, -1)


def test_a_sweep_that_cannot_run_is_not_evaluated_not_clean(tmp_path: Path) -> None:
    def broken(_root: Path) -> list[int]:
        raise AssertionError("sweep broke")

    reach = Reach(name="synthetic-broken", discover=broken, pinned_floor=10, what="items")
    row = evaluate_reach(reach, tmp_path, _no_base)
    assert row.verdict.value == NOT_EVALUATED and "sweep failed" in row.reason


def test_classify_reads_the_base_only_past_the_ceiling() -> None:
    assert classify(4, 5, _no_base)[0] is Verdict.OK
    assert classify(5, 5, _no_base)[0] is Verdict.AT_CEILING
    assert classify(6, 5, lambda: 9) == (Verdict.ALREADY_BREACHING, 9)


def test_a_guard_module_that_did_not_import_is_named_as_not_evaluated() -> None:
    (row,) = import_failure_rows({"repo_tests.broken_guard": "ImportError: x"})
    assert row.verdict is Verdict.NOT_EVALUATED and "ImportError: x" in row.reason
    assert "- `module repo_tests.broken_guard`: guard module failed to import" in render([row])


@pytest.mark.reach_floor
def test_every_absolute_ratchet_has_headroom_on_the_tree_that_lands() -> None:
    from repo_tests._paths import repo_root  # noqa: PLC0415
    from repo_tests._reach_base import base_population  # noqa: PLC0415

    import_failures = import_every_guard()
    with contextlib.suppress(BaseUnavailable):  # one base process for every pin; without a base each keeps its window
        _reach_base.prefetch_base()
    declared = [r for r in REGISTRY.values() if not r.name.startswith("self-check::") and r.module]
    assert len(declared) >= 100, f"the population (registered declarations) reads as empty: {len(declared)}"
    rows = [evaluate_reach(reach, repo_root(), base_population) for reach in declared] + import_failure_rows(
        import_failures
    )
    assert any(r.verdict is not Verdict.NOT_EVALUATED for r in rows), "no absolute declaration was evaluated"
    report = render(rows)
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(report)
    crossed = breaching_rows(rows)
    if not staleness_enforced():  # a stack tip, train head or merge group enforces; elsewhere the report is the product
        return
    assert not crossed, "this tree crosses an absolute ratchet ceiling the base was within:\n" + "\n".join(
        f"  {r.name}: count {r.count} > ceiling {r.ceiling} (base {r.base_count})" for r in crossed
    )
