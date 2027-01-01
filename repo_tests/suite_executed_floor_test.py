# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python suite never passes a run it cannot vouch for: the executed floor and whole files (#21359, #22910).

Restored from ``preboard_guard_lane_verdict_21359_test.py``. The verdict is exercised on synthetic shard output,
each state beside the control that proves the check can turn the other way: a skipped test is not an executed
one, a recorded test file that produced nothing is a loss, and the floor is judged over the UNION of the shards
(each shard runs only its slice of the roots, so a per-shard floor would fail every shard).

What this does not cover: the workflow wiring (``suite_evidence_wiring_test.py``) and a real stack run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import suite_evidence
from repo_tests import _suite_evidence_support as support
from repo_tests._suite_evidence_support import failing, passing, shard_artifact, skipped

_M = "repo_tests/m_test.py"
_OTHER = "repo_tests/other_test.py"
_SKIP_FILE, _SKIP_REASON = support.SKIP_FILE, support.SKIP_REASON


def _problems(result) -> list[str]:
    return result["problems"]


def test_a_complete_clean_run_is_success(tmp_path) -> None:
    result = support.evidence_verdict(
        tmp_path, [shard_artifact(1, 2, passing(_M, 5)), shard_artifact(2, 2, passing(_M, 5))]
    )
    assert result["status"] == "success" and result["executed"] == 10 and result["shards"] == 2


def test_the_floor_is_judged_over_the_union_not_per_shard(tmp_path) -> None:
    # Each shard executes 4, below the floor of 6; together they execute 8. A per-shard floor would fail both.
    result = support.evidence_verdict(
        tmp_path, [shard_artifact(1, 2, passing(_M, 4), floor=6), shard_artifact(2, 2, passing(_M, 4), floor=6)]
    )
    assert result["status"] == "success", _problems(result)


def test_a_run_executing_fewer_tests_than_the_floor_is_red_and_one_at_it_is_not(tmp_path) -> None:
    assert (
        support.evidence_verdict(tmp_path / "a", [shard_artifact(1, 1, passing(_M, 4), floor=6)])["status"] == "failure"
    )
    assert (
        support.evidence_verdict(tmp_path / "b", [shard_artifact(1, 1, passing(_M, 4), floor=4)])["status"] == "success"
    )


def test_a_mass_skip_cannot_satisfy_the_floor(tmp_path) -> None:
    rows = passing(_M, 3) + [skipped(_SKIP_FILE, f"test_{i}", _SKIP_REASON) for i in range(97)]
    result = support.evidence_verdict(tmp_path, [shard_artifact(1, 1, rows, floor=90)])
    assert result["status"] == "failure", "100 collected, 3 executed: a floor on collected tests would pass this"
    assert (
        support.evidence_verdict(tmp_path / "ok", [shard_artifact(1, 1, rows, floor=3)])["status"]
        == "success_with_skips"
    )


def test_a_tests_outside_the_guard_roots_do_not_count_toward_the_floor(tmp_path) -> None:
    rows = passing("autobot-backend/tests/x_test.py", 50)
    assert support.evidence_verdict(tmp_path, [shard_artifact(1, 1, rows, floor=5)])["status"] == "failure"


def test_every_failure_is_listed_with_its_node_id_and_first_line(tmp_path) -> None:
    rows = passing(_M, 4) + [failing(_M, "test_a[x]"), failing(_M, "test_b")]
    result = support.evidence_verdict(tmp_path, [shard_artifact(1, 1, rows)])
    assert result["status"] == "failure"
    assert f"failed: {_M}::test_a[x] (failure): AssertionError: too big" in _problems(result)


def test_a_missing_shard_is_red_not_a_smaller_green(tmp_path) -> None:
    result = support.evidence_verdict(tmp_path, [shard_artifact(1, 2, passing(_M, 50))])
    assert result["status"] == "failure" and "shards reported" in _problems(result)[0]


def test_no_report_at_all_is_red(tmp_path) -> None:
    result = support.evidence_verdict(tmp_path, [])
    assert result["status"] == "failure" and _problems(result)[0] == "no shard reported"


def test_a_truncated_junit_file_is_red_with_a_problem_that_names_the_shard(tmp_path) -> None:
    good, bad = shard_artifact(1, 2, passing(_M, 5)), shard_artifact(2, 2, passing(_M, 5))
    bad["junit"] = bad["junit"][: len(bad["junit"]) // 2]
    result = support.evidence_verdict(tmp_path, [good, bad])
    assert result["status"] == "failure" and result["executed"] == 5
    assert any(p.startswith("shard 2: junit.xml is unreadable") for p in _problems(result))


def test_an_unreadable_shard_meta_is_a_problem_not_a_crash(tmp_path) -> None:
    support.write_shards(tmp_path, [shard_artifact(1, 2, passing(_M, 5))])
    broken = tmp_path / "python-suite-evidence-2"
    broken.mkdir()
    (broken / "shard-meta.json").write_text('{"shard": 2,', encoding="utf-8")
    result = suite_evidence.evaluate_suite_evidence(tmp_path, 0)
    assert result["status"] == "failure" and any("python-suite-evidence-2" in p for p in _problems(result))


# ------------------------------------------------------------------ whole files


def test_a_recorded_file_that_produced_no_test_is_red_and_named(tmp_path) -> None:
    required = [_M, _OTHER]
    result = support.evidence_verdict(tmp_path / "a", [shard_artifact(1, 1, passing(_M, 9), required_files=required)])
    assert result["status"] == "failure" and any(_OTHER in p for p in _problems(result))
    both = [shard_artifact(1, 1, passing(_M, 9) + passing(_OTHER, 1), required_files=required)]
    assert support.evidence_verdict(tmp_path / "b", both)["status"] == "success"


def test_a_recorded_file_is_satisfied_by_a_test_in_another_shard(tmp_path) -> None:
    shards = [
        shard_artifact(1, 2, passing(_M, 5), required_files=[_M, _OTHER]),
        shard_artifact(2, 2, passing(_OTHER, 1)),
    ]
    assert support.evidence_verdict(tmp_path, shards)["status"] == "success"


def test_only_an_allowlisted_skip_counts_as_a_file_producing_a_test(tmp_path) -> None:
    rows = passing(_M, 5) + [skipped(_SKIP_FILE, "t", _SKIP_REASON)]
    allowed = support.evidence_verdict(tmp_path / "a", [shard_artifact(1, 1, rows, required_files=[_M, _SKIP_FILE])])
    assert allowed["status"] == "success_with_skips"
    unreviewed = passing(_M, 5) + [skipped(_OTHER, "t", "unreviewed")]
    result = support.evidence_verdict(tmp_path / "b", [shard_artifact(1, 1, unreviewed, required_files=[_M, _OTHER])])
    assert result["status"] == "failure" and any(_OTHER in p for p in _problems(result))


def test_a_file_the_record_does_not_know_is_not_required(tmp_path) -> None:
    rows = passing(_M, 5) + passing("repo_tests/newer_than_the_record_test.py", 2)
    assert support.evidence_verdict(tmp_path, [shard_artifact(1, 1, rows, required_files=[_M])])["status"] == "success"


# ------------------------------------------------------------------ the durations record the shards read
#
# ``.test_durations`` is cached, not committed (#22743): a cold cache leaves it absent. The properties below are
# asserted on a synthetic record on every run, and on the restored record whenever there is one, so a cold cache
# cannot turn them into a vacuous pass or a permanent skip.

_PER_ROOT = 80


def _synthetic_root(tmp_path: Path) -> Path:
    record: dict[str, float] = {}
    for guard_root in suite_evidence.GUARD_ROOTS:
        (tmp_path / guard_root).mkdir(parents=True, exist_ok=True)
        for number in range(_PER_ROOT):
            name = f"{guard_root}/synthetic_{number}_test.py"
            (tmp_path / name).write_text("", encoding="utf-8")
            record[f"{name}::test_a"] = 0.5
    record["autobot-backend/tests/x_test.py::test_a"] = 9.0  # a product root: the floor must not take it
    (tmp_path / suite_evidence.DURATIONS_FILE).write_text(json.dumps(record), encoding="utf-8")
    return tmp_path


@pytest.fixture(params=["synthetic", "restored"])
def record_root(request, tmp_path) -> Path:
    if request.param == "synthetic":
        return _synthetic_root(tmp_path)
    if not (support.ROOT / suite_evidence.DURATIONS_FILE).is_file():
        pytest.skip(
            f"{suite_evidence.DURATIONS_FILE} is not restored (cold Actions cache); the synthetic record covers it"
        )
    return support.ROOT


def test_the_required_files_are_the_recorded_files_that_still_exist(record_root) -> None:
    required = suite_evidence.required_files(record_root)
    recorded = {n.split("::", 1)[0] for n in suite_evidence.guard_durations(record_root)}
    assert len(required) > 500 or record_root != support.ROOT
    assert required and set(required) <= recorded
    assert all((record_root / f).is_file() for f in required)
    assert any(f.startswith(root + "/") for f in required for root in ("tools", "autobot_shared"))


def test_a_cold_cache_requires_no_file_and_the_floor_is_one(tmp_path) -> None:
    assert suite_evidence.required_files(tmp_path) == [] and suite_evidence.floor_for(tmp_path) == 1


def test_the_floor_is_ninety_percent_of_the_recorded_guard_tests(record_root) -> None:
    recorded = suite_evidence.guard_durations(record_root)
    assert suite_evidence.floor_for(record_root) == int(len(recorded) * suite_evidence.FLOOR_RATIO)
    assert all(suite_evidence.under_roots(n) for n in recorded)


def test_meta_records_the_tree_it_tested(record_root) -> None:
    meta = suite_evidence.build_meta(record_root, 2, 6)
    assert meta["shard"] == 2 and meta["splits"] == 6 and meta["required_files"]
    assert meta["floor"] == suite_evidence.floor_for(record_root)
