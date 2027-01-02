# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A phase that skipped checks reports no completion figure (#17089).

Split from ``phase_validation_paths_and_skips_17089_test.py`` (#20820), which
describes both defects and keeps the path guards. Held here: what ``phase_score``
may report when checks were skipped or are verified by another workflow.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests.phase_validation_paths_and_skips_17089_test import _SYSTEM, _criteria_gate_lists

from tools.lint import _parse_cache as parse_cache

_POLICY = Path("autobot-infrastructure/shared/scripts/phase_score.py")

_FRONTEND_GATE = ".github/workflows/_gate-frontend-test.yml"

#: The loaded policy module, so repeated calls neither re-execute it nor
#: re-enter `sys.modules`.
_POLICY_MODULE: list = []


def _policy():
    """``phase_score`` loaded by path -- it imports nothing but the stdlib.

    It must be in ``sys.modules`` WHILE the module body runs, because
    ``dataclasses`` resolves ``cls.__module__`` through it and the class body
    raises without it. It must NOT stay there afterwards: the suite's
    sys.modules leak guard fails a test file that installs a key outside
    ``repo_tests/``, and it was right to -- a module left in ``sys.modules``
    under a bare name can be picked up by anything later in the same process,
    and the first file to notice was an unrelated one several shards away.

    So the registration is scoped to the exec and removed in a ``finally``.
    """
    if not _POLICY_MODULE:
        spec = importlib.util.spec_from_file_location("phase_score", repo_root() / _POLICY)
        module = importlib.util.module_from_spec(spec)
        sys.modules["phase_score"] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop("phase_score", None)
        _POLICY_MODULE.append(module)
    return _POLICY_MODULE[0]


class TestSkippedCanNeverReadAsComplete:
    """AC1/AC4: the inversion that made a 2-of-2 file sweep read as 100% done."""

    def test_a_phase_with_a_skipped_group_is_not_complete_even_at_100_percent(self) -> None:
        # Phase 6's exact CI shape: both structural checks pass, every live
        # group skipped. This is the case that reported "100% complete".
        score = _policy().PhaseScore(ran=2, passed=2, skipped=("endpoints", "ui_features"))

        assert score.percentage == 100.0, "the ratio of what ran is still reported"
        assert score.complete is False, "a phase with skipped checks must never read as complete"
        assert score.status == "structural-presence-only"

    def test_the_report_omits_completion_percentage_entirely_when_anything_was_skipped(self) -> None:
        # Absent, not zero and not null: a consumer reaching for it gets a
        # KeyError rather than a number it would have believed.
        report = _policy().PhaseScore(ran=2, passed=2, skipped=("endpoints",)).as_report()

        assert "completion_percentage" not in report
        assert report["structural_presence_percentage"] == 100.0
        assert report["not_checked"] == {"endpoints": _policy().NOT_CHECKED}
        assert "endpoints" in report["why_not_complete"]

    def test_a_full_run_still_reports_completion(self) -> None:
        # The control. Without it, every assertion above is satisfied by a
        # policy that refuses to report completion under any circumstances.
        report = _policy().PhaseScore(ran=9, passed=9).as_report()

        assert report["completion_percentage"] == 100.0
        assert report["complete"] is True
        assert report["status"] == "complete"
        assert "not_checked" not in report

    @pytest.mark.parametrize("passed,expected", [(0, 0.0), (1, 50.0), (2, 100.0)])
    def test_the_ratio_is_of_what_ran(self, passed: int, expected: float) -> None:
        assert _policy().PhaseScore(ran=2, passed=passed).percentage == expected

    def test_nothing_ran_is_zero_and_not_complete(self) -> None:
        score = _policy().PhaseScore(ran=0, passed=0)

        assert score.percentage == 0.0
        assert score.complete is False


class TestTheOverallFiguresDistinguishTheTwo:
    """The top-level keys the CI gate and the step summary read."""

    def test_overall_maturity_is_none_when_a_group_was_skipped(self) -> None:
        policy = _policy()
        skipped = policy.PhaseScore(ran=2, passed=2, skipped=("endpoints",))

        aggregate = policy.overall([(skipped, 100.0)])

        assert aggregate["overall_maturity"] is None, "maturity was not measured, so it is not a number"
        assert aggregate["structural_presence"] == 100.0
        assert aggregate["measures"] == "structural presence only"
        assert aggregate["phases_complete"] == 0

    def test_ready_for_production_is_none_rather_than_false_when_unassessed(self) -> None:
        # False would read as "assessed and failed" to anything rendering this.
        policy = _policy()
        aggregate = policy.overall([(policy.PhaseScore(ran=2, passed=2, skipped=("services",)), 100.0)])

        assert aggregate["ready_for_production"] is None

    def test_a_full_run_produces_a_maturity_figure(self) -> None:
        policy = _policy()
        aggregate = policy.overall([(policy.PhaseScore(ran=10, passed=9), 100.0)])

        assert aggregate["overall_maturity"] == 90.0
        assert aggregate["measures"] == "completion"
        assert aggregate["ready_for_production"] is True

    def test_weighting_follows_the_declared_weights(self) -> None:
        policy = _policy()
        full = policy.PhaseScore(ran=1, passed=1)
        empty = policy.PhaseScore(ran=1, passed=0)

        assert policy.overall([(full, 75.0), (empty, 25.0)])["structural_presence"] == 75.0


class TestTheSkipListStaysInStepWithWhatIsSkipped:
    """The stale-list failure mode, applied to the skip list itself."""

    def test_every_feature_type_the_validator_iterates_is_in_live_stack_groups(self) -> None:
        # `_validate_phase_features` iterates a hard-coded list of feature
        # types. If one is added there and not here, that group would be
        # silently skipped in CI and never reported as unchecked -- the same
        # under-reporting this issue is about, one level down.
        source = (repo_root() / _SYSTEM).read_text(encoding="utf-8")
        function = next(
            node
            for node in ast.walk(parse_cache.parse(source))
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == "_validate_phase_features"
        )
        listed = next(
            [ast.literal_eval(e) for e in stmt.value.elts]
            for stmt in ast.walk(function)
            if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == "feature_types" for t in stmt.targets)
        )

        assert listed, "parsed no feature types -- the validator's shape changed"
        groups = set(_policy().LIVE_STACK_GROUPS)
        assert set(listed) <= groups, (
            "these feature types are iterated by _validate_phase_features but absent from "
            f"LIVE_STACK_GROUPS, so skipping them would go unreported: {sorted(set(listed) - groups)}"
        )


class TestAPhaseVerifiedElsewhereReportsNoScore:
    """AC3: the UI/UX phase links to the real gates and reports no percentage.

    Whether a UI is consistent, responsive and internationalised is not a
    question a file-existence sweep can answer at any percentage. The owner's
    objection was to a number, so the fix is to stop producing one for that
    phase rather than to produce a better-labelled one.
    """

    _UI_PHASE = "Phase 6: Enhanced UI/UX"

    def test_the_ui_phase_declares_the_workflows_that_verify_it(self) -> None:
        gates = dict(_criteria_gate_lists()).get(self._UI_PHASE)

        assert gates, f"{self._UI_PHASE} declares no authoritative_gates"
        for gate in gates:
            assert (repo_root() / gate).exists(), f"{self._UI_PHASE} names a workflow that does not exist: {gate}"

    def test_a_deferring_phase_reports_neither_percentage(self) -> None:
        report = _policy().PhaseScore(ran=2, passed=2, skipped=("endpoints",), defers_to=(_FRONTEND_GATE,)).as_report()

        assert not [
            key for key in report if "percentage" in key
        ], f"a deferring phase must publish no figure of its own; got {sorted(report)}"
        assert report["status"] == "deferred-to-dedicated-gates"
        assert report["complete"] is False
        assert report["authoritative_gates"] == [_FRONTEND_GATE]
        assert "frontend-test" in report["why_no_score"]

    def test_a_deferring_phase_contributes_nothing_to_the_aggregate(self) -> None:
        # Otherwise its number still reaches the CI gate through the average,
        # and "reports no score" would be true of the phase and false of the run.
        policy = _policy()
        deferring = policy.PhaseScore(ran=2, passed=2, defers_to=(_FRONTEND_GATE,))
        scored = policy.PhaseScore(ran=4, passed=2)

        aggregate = policy.overall([(deferring, 100.0), (scored, 100.0)])

        assert aggregate["structural_presence"] == 50.0, "the scored phase alone, not averaged with a 100"
        assert aggregate["phases_excluded_from_score"] == 1
        assert aggregate["verified_by_dedicated_gates"] == [_FRONTEND_GATE]

    def test_a_non_deferring_phase_still_contributes(self) -> None:
        # The control: without it, an `overall` that excluded everything would
        # satisfy the assertion above.
        policy = _policy()
        aggregate = policy.overall([(policy.PhaseScore(ran=4, passed=3), 100.0)])

        assert aggregate["structural_presence"] == 75.0
        assert aggregate["phases_excluded_from_score"] == 0
